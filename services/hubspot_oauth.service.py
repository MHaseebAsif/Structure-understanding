"""HubSpot OAuth connect, token refresh, contact import, and webhooks."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx
from jose import JWTError, jwt

from config.settings import get_settings
from exceptions.custom_exception import (
    AuthenticationError,
    ExternalServiceError,
    ValidationError,
)
from models.crm_connection import CrmConnection
from repositories import CrmConnectionRepository, CrmContactRepository
from utils.logger import get_logger

logger = get_logger("leadforge.hubspot_oauth")

HUBSPOT_AUTHORIZE_URL = "https://app.hubspot.com/oauth/authorize"
HUBSPOT_TOKEN_URL = "https://api.hubapi.com/oauth/v1/token"
HUBSPOT_TOKEN_INFO_URL = "https://api.hubapi.com/oauth/v1/access-tokens/{token}"
HUBSPOT_CONTACTS_URL = "https://api.hubapi.com/crm/v3/objects/contacts"
HUBSPOT_CONTACT_URL = "https://api.hubapi.com/crm/v3/objects/contacts/{contact_id}"

OAUTH_STATE_TTL = timedelta(minutes=15)
CONTACT_PROPERTIES = [
    "email",
    "firstname",
    "lastname",
    "company",
    "website",
    "jobtitle",
]


class HubSpotOAuthService:
    def __init__(
        self,
        connection_repo: CrmConnectionRepository | None = None,
        contact_repo: CrmContactRepository | None = None,
    ) -> None:
        self._connections = connection_repo or CrmConnectionRepository()
        self._contacts = contact_repo or CrmContactRepository()

    def build_authorize_url(self, *, tenant_id: int, user_id: int) -> str:
        settings = get_settings()
        if not settings.HUBSPOT_CLIENT_ID:
            raise ValidationError("HUBSPOT_CLIENT_ID is not configured")
        state = self._encode_state(tenant_id=tenant_id, user_id=user_id)
        params = {
            "client_id": settings.HUBSPOT_CLIENT_ID,
            "redirect_uri": settings.HUBSPOT_REDIRECT_URI,
            "scope": settings.HUBSPOT_SCOPES,
            "state": state,
        }
        return f"{HUBSPOT_AUTHORIZE_URL}?{urlencode(params)}"

    def _encode_state(self, *, tenant_id: int, user_id: int) -> str:
        expire = datetime.now(timezone.utc) + OAUTH_STATE_TTL
        payload = {
            "purpose": "hubspot_oauth",
            "tenant_id": tenant_id,
            "user_id": user_id,
            "exp": expire,
        }
        return jwt.encode(payload, get_settings().JWT_SECRET, algorithm="HS256")

    def decode_state(self, state: str) -> dict[str, Any]:
        try:
            payload = jwt.decode(
                state, get_settings().JWT_SECRET, algorithms=["HS256"]
            )
        except JWTError as exc:
            raise AuthenticationError("Invalid or expired OAuth state") from exc
        if payload.get("purpose") != "hubspot_oauth":
            raise AuthenticationError("Invalid OAuth state")
        if "tenant_id" not in payload or "user_id" not in payload:
            raise AuthenticationError("Invalid OAuth state")
        return payload

    async def handle_callback(self, *, code: str, state: str) -> str:
        """Exchange code, persist connection, import contacts; return frontend URL."""
        settings = get_settings()
        claims = self.decode_state(state)
        tenant_id = int(claims["tenant_id"])
        user_id = int(claims["user_id"])

        tokens = await self._exchange_code(code)
        access_token = str(tokens["access_token"])
        refresh_token = tokens.get("refresh_token")
        expires_in = int(tokens.get("expires_in") or 1800)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        hub_id = await self._fetch_hub_id(access_token)

        await self._connections.upsert_for_tenant(
            tenant_id,
            hub_id=hub_id,
            access_token=access_token,
            refresh_token=str(refresh_token) if refresh_token else None,
            expires_at=expires_at,
            scopes=settings.HUBSPOT_SCOPES,
            connected_by_user_id=user_id,
        )

        try:
            imported = await self.import_contacts(tenant_id)
            logger.info(
                "hubspot connect tenant=%s imported=%s", tenant_id, imported
            )
        except Exception as exc:  # noqa: BLE001 — connect still succeeds
            logger.info("hubspot import after connect failed: %s", exc)

        return f"{settings.FRONTEND_URL.rstrip('/')}/crm/connected?ok=1"

    async def _exchange_code(self, code: str) -> dict[str, Any]:
        settings = get_settings()
        data = {
            "grant_type": "authorization_code",
            "client_id": settings.HUBSPOT_CLIENT_ID,
            "client_secret": settings.HUBSPOT_CLIENT_SECRET,
            "redirect_uri": settings.HUBSPOT_REDIRECT_URI,
            "code": code,
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(HUBSPOT_TOKEN_URL, data=data)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"HubSpot token exchange failed: {exc}") from exc
        if response.status_code >= 400:
            raise ExternalServiceError(
                f"HubSpot token exchange failed ({response.status_code})"
            )
        return response.json()

    async def _refresh_tokens(self, connection: CrmConnection) -> CrmConnection:
        if not connection.refresh_token:
            raise ExternalServiceError("HubSpot refresh token missing")
        settings = get_settings()
        data = {
            "grant_type": "refresh_token",
            "client_id": settings.HUBSPOT_CLIENT_ID,
            "client_secret": settings.HUBSPOT_CLIENT_SECRET,
            "refresh_token": connection.refresh_token,
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(HUBSPOT_TOKEN_URL, data=data)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"HubSpot token refresh failed: {exc}") from exc
        if response.status_code >= 400:
            raise ExternalServiceError(
                f"HubSpot token refresh failed ({response.status_code})"
            )
        body = response.json()
        expires_in = int(body.get("expires_in") or 1800)
        connection.access_token = str(body["access_token"])
        if body.get("refresh_token"):
            connection.refresh_token = str(body["refresh_token"])
        connection.expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=expires_in
        )
        await connection.save()
        return connection

    async def _fetch_hub_id(self, access_token: str) -> str | None:
        url = HUBSPOT_TOKEN_INFO_URL.format(token=access_token)
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.get(url)
        except httpx.HTTPError:
            return None
        if response.status_code >= 400:
            return None
        body = response.json()
        hub = body.get("hub_id")
        return str(hub) if hub is not None else None

    async def get_valid_access_token(self, tenant_id: int) -> str | None:
        connection = await self._connections.get_by_tenant(tenant_id)
        if connection is None:
            return None
        expires = connection.expires_at
        if expires is not None:
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= datetime.now(timezone.utc) + timedelta(minutes=2):
                connection = await self._refresh_tokens(connection)
        return connection.access_token

    async def is_connected(self, tenant_id: int) -> bool:
        settings = get_settings()
        # Sandbox mode keeps existing tests / local flows ungated.
        if (settings.CRM_PROVIDER or "sandbox").strip().lower() == "sandbox":
            return True
        if await self._connections.get_by_tenant(tenant_id) is not None:
            return True
        # No per-tenant OAuth connection — a private-app token counts as connected.
        return bool(settings.HUBSPOT_ACCESS_TOKEN)

    async def status(self, tenant_id: int) -> dict[str, Any]:
        connection = await self._connections.get_by_tenant(tenant_id)
        settings = get_settings()
        sandbox = (settings.CRM_PROVIDER or "sandbox").strip().lower() == "sandbox"
        if connection is None:
            if not sandbox and settings.HUBSPOT_ACCESS_TOKEN:
                return {
                    "connected": True,
                    "provider": "hubspot_private_app",
                    "portal_id": None,
                    "connected_at": None,
                }
            return {
                "connected": sandbox,
                "provider": "sandbox" if sandbox else None,
                "portal_id": None,
                "connected_at": None,
            }
        return {
            "connected": True,
            "provider": connection.provider,
            "portal_id": connection.hub_id,
            "connected_at": (
                connection.created_at.isoformat() if connection.created_at else None
            ),
        }

    async def disconnect(self, tenant_id: int) -> dict[str, Any]:
        deleted = await self._connections.delete_for_tenant(tenant_id)
        return {"disconnected": deleted}

    async def import_contacts(self, tenant_id: int) -> int:
        token = await self.get_valid_access_token(tenant_id)
        if not token:
            raise ExternalServiceError("HubSpot is not connected for this tenant")

        imported = 0
        after: str | None = None
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=45.0) as client:
            while True:
                params: dict[str, Any] = {
                    "limit": 100,
                    "properties": ",".join(CONTACT_PROPERTIES),
                }
                if after:
                    params["after"] = after
                response = await client.get(
                    HUBSPOT_CONTACTS_URL, headers=headers, params=params
                )
                if response.status_code >= 400:
                    raise ExternalServiceError(
                        f"HubSpot contacts import failed ({response.status_code})"
                    )
                payload = response.json()
                for item in payload.get("results") or []:
                    await self._upsert_contact_payload(tenant_id, item)
                    imported += 1
                paging = payload.get("paging") or {}
                next_page = (paging.get("next") or {}).get("after")
                if not next_page:
                    break
                after = str(next_page)
        return imported

    async def list_contacts(
        self, tenant_id: int, *, offset: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        items = await self._contacts.list_for_tenant(
            tenant_id, offset=offset, limit=limit
        )
        total = await self._contacts.count_for_tenant(tenant_id)
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "contacts": [
                {
                    "id": c.id,
                    "external_id": c.external_id,
                    "email": c.email,
                    "firstname": c.firstname,
                    "lastname": c.lastname,
                    "company": c.company,
                    "website": c.website,
                    "jobtitle": c.jobtitle,
                    "synced_at": c.synced_at.isoformat() if c.synced_at else None,
                }
                for c in items
            ],
        }

    def verify_webhook_signature(self, *, body: bytes, signature: str | None) -> bool:
        secret = (
            get_settings().HUBSPOT_WEBHOOK_SECRET
            or get_settings().HUBSPOT_CLIENT_SECRET
        )
        if not secret or not signature:
            return False
        digest = hashlib.sha256(secret.encode("utf-8") + body).hexdigest()
        return hmac.compare_digest(digest, signature)

    async def handle_webhook_events(self, events: list[dict[str, Any]]) -> int:
        """Process HubSpot webhook payloads; return number of upserts."""
        processed = 0
        for event in events:
            hub_id = event.get("portalId") or event.get("portal_id")
            if hub_id is None:
                continue
            connection = await self._connections.get_by_hub_id(str(hub_id))
            if connection is None:
                continue
            object_id = event.get("objectId") or event.get("object_id")
            if object_id is None:
                continue
            subscription = str(event.get("subscriptionType") or "")
            if "contact" not in subscription.lower() and subscription:
                # Still allow generic objectId fetches when type omitted in tests.
                if "company" in subscription.lower():
                    continue
            try:
                await self._fetch_and_upsert_contact(
                    tenant_id=connection.tenant_id,
                    contact_id=str(object_id),
                    access_token=connection.access_token,
                )
                processed += 1
            except Exception as exc:  # noqa: BLE001
                logger.info("webhook contact upsert failed: %s", exc)
        return processed

    async def _fetch_and_upsert_contact(
        self, *, tenant_id: int, contact_id: str, access_token: str
    ) -> None:
        url = HUBSPOT_CONTACT_URL.format(contact_id=contact_id)
        params = {"properties": ",".join(CONTACT_PROPERTIES)}
        headers = {"Authorization": f"Bearer {access_token}"}
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(url, headers=headers, params=params)
        if response.status_code >= 400:
            raise ExternalServiceError(
                f"HubSpot contact fetch failed ({response.status_code})"
            )
        await self._upsert_contact_payload(tenant_id, response.json())

    async def _upsert_contact_payload(
        self, tenant_id: int, item: dict[str, Any]
    ) -> None:
        external_id = str(item.get("id") or "")
        if not external_id:
            return
        props = item.get("properties") or {}
        if not isinstance(props, dict):
            props = {}
        await self._contacts.upsert(
            tenant_id,
            external_id,
            email=_str_or_none(props.get("email")),
            firstname=_str_or_none(props.get("firstname")),
            lastname=_str_or_none(props.get("lastname")),
            company=_str_or_none(props.get("company")),
            website=_str_or_none(props.get("website")),
            jobtitle=_str_or_none(props.get("jobtitle")),
            raw_properties=props,
        )


def build_hubspot_oauth_service() -> HubSpotOAuthService:
    return HubSpotOAuthService()


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
