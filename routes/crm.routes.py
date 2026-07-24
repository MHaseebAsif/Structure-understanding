import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse

from exceptions.custom_exception import AuthenticationError, ValidationError
from helpers import get_hubspot_oauth_service
from middleware import get_current_tenant, get_current_user, require_crm_connected
from models.tenant import Tenant
from models.user import User
from services.hubspot_oauth_service import HubSpotOAuthService

router = APIRouter(prefix="/crm", tags=["crm"])


@router.get("/hubspot/authorize")
async def hubspot_authorize(
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
    user: Annotated[User, Depends(get_current_user)],
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
) -> RedirectResponse:
    url = oauth.build_authorize_url(tenant_id=tenant.id, user_id=user.id)
    return RedirectResponse(url=url, status_code=302)


@router.get("/hubspot/callback")
async def hubspot_callback(
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    if not code or not state:
        raise ValidationError("Missing OAuth code or state")
    frontend_url = await oauth.handle_callback(code=code, state=state)
    return RedirectResponse(url=frontend_url, status_code=302)


@router.post("/hubspot/webhook")
async def hubspot_webhook(
    request: Request,
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
) -> dict[str, Any]:
    body = await request.body()
    signature = request.headers.get("X-HubSpot-Signature")
    if not oauth.verify_webhook_signature(body=body, signature=signature):
        raise AuthenticationError("Invalid HubSpot webhook signature")
    try:
        payload = json.loads(body.decode("utf-8") or "[]")
    except json.JSONDecodeError as exc:
        raise ValidationError("Invalid webhook JSON") from exc
    events = payload if isinstance(payload, list) else [payload]
    processed = await oauth.handle_webhook_events(events)
    return {"processed": processed}


@router.get("/status")
async def crm_status(
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
) -> dict[str, Any]:
    return await oauth.status(tenant.id)


@router.post("/disconnect")
async def crm_disconnect(
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
) -> dict[str, Any]:
    return await oauth.disconnect(tenant.id)


@router.get("/contacts")
async def list_crm_contacts(
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    oauth: Annotated[HubSpotOAuthService, Depends(get_hubspot_oauth_service)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, Any]:
    return await oauth.list_contacts(tenant.id, offset=offset, limit=limit)
