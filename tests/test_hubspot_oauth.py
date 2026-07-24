"""HubSpot OAuth, CRM gate, import, webhook, and outbound sync tests."""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from models import CrmConnection, CrmContact, PipelineRun, Tenant, User
from config.constants import FlagColor, PipelineRunStatus
from repositories import LeadRepository
from services.crm_service import CrmService, SandboxCrmProvider
from services.hubspot_oauth_service import HubSpotOAuthService


@pytest.fixture
def client(db):
    from main import app

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    with TestClient(app) as test_client:
        yield test_client
    app.router.lifespan_context = original


def _signup(client: TestClient, email: str, name: str = "CRM Co") -> str:
    from tests.conftest import latest_otp_code

    response = client.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": "password123"},
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    verify = client.post(
        "/auth/verify-otp",
        json={
            "pending_token": pending["pending_token"],
            "code": latest_otp_code(email),
        },
    )
    assert verify.status_code == 200, verify.text
    return verify.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_auth_me_includes_crm_connected_sandbox(client):
    token = _signup(client, "crm-me@example.com")
    response = client.get("/auth/me", headers=_auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["crm_connected"] is True  # sandbox provider


@pytest.mark.asyncio
async def test_crm_gate_blocks_when_hubspot_without_connection(client, monkeypatch):
    from config.settings import get_settings

    monkeypatch.setenv("CRM_PROVIDER", "hubspot")
    # No per-tenant OAuth connection AND no private-app token configured.
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "")
    get_settings.cache_clear()
    try:
        token = _signup(client, "gated@example.com")
        response = client.get("/pipelines", headers=_auth(token))
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "CRM_NOT_CONNECTED"

        # CRM connect endpoints remain available.
        status = client.get("/crm/status", headers=_auth(token))
        assert status.status_code == 200
        assert status.json()["connected"] is False
    finally:
        monkeypatch.setenv("CRM_PROVIDER", "sandbox")
        get_settings.cache_clear()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_oauth_state_round_trip_and_callback_persists_connection(client, db):
    token = _signup(client, "oauth@example.com")
    me = client.get("/auth/me", headers=_auth(token)).json()
    tenant_id = me["tenant_id"]
    user_id = me["user_id"]

    oauth = HubSpotOAuthService()
    url = oauth.build_authorize_url(tenant_id=tenant_id, user_id=user_id)
    assert "client_id=test-client-id" in url
    assert "state=" in url

    # Pull state from authorize URL.
    state = url.split("state=")[1].split("&")[0]
    claims = oauth.decode_state(state)
    assert claims["tenant_id"] == tenant_id

    token_response = {
        "access_token": "access-abc",
        "refresh_token": "refresh-abc",
        "expires_in": 1800,
    }
    contact_page = {
        "results": [
            {
                "id": "101",
                "properties": {
                    "email": "ada@acme.com",
                    "firstname": "Ada",
                    "lastname": "Lovelace",
                    "company": "Acme",
                    "website": "https://acme.example",
                    "jobtitle": "CEO",
                },
            }
        ],
        "paging": {},
    }

    async def fake_post(url, **kwargs):
        mock = AsyncMock()
        mock.status_code = 200
        mock.json = lambda: token_response
        return mock

    async def fake_get(url, **kwargs):
        mock = AsyncMock()
        mock.status_code = 200
        if "access-tokens" in str(url):
            mock.json = lambda: {"hub_id": 555}
        else:
            mock.json = lambda: contact_page
        return mock

    with patch("httpx.AsyncClient") as client_cls:
        instance = AsyncMock()
        instance.__aenter__.return_value = instance
        instance.__aexit__.return_value = None
        instance.post = fake_post
        instance.get = fake_get
        client_cls.return_value = instance

        redirect = client.get(
            "/crm/hubspot/callback",
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
    assert redirect.status_code == 302
    assert "/crm/connected?ok=1" in redirect.headers["location"]

    conn = await CrmConnection.get_or_none(tenant_id=tenant_id)
    assert conn is not None
    assert conn.access_token == "access-abc"
    assert conn.hub_id == "555"

    contact = await CrmContact.get_or_none(tenant_id=tenant_id, external_id="101")
    assert contact is not None
    assert contact.email == "ada@acme.com"


@pytest.mark.asyncio
async def test_import_upserts_by_external_id(db):
    tenant = await Tenant.create(name="Upsert Co", api_key="upsert-key")
    await CrmConnection.create(
        tenant_id=tenant.id,
        provider="hubspot",
        hub_id="9",
        access_token="tok",
        refresh_token="ref",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    oauth = HubSpotOAuthService()
    await oauth._upsert_contact_payload(
        tenant.id,
        {
            "id": "77",
            "properties": {"email": "a@b.com", "firstname": "A", "company": "Co"},
        },
    )
    await oauth._upsert_contact_payload(
        tenant.id,
        {
            "id": "77",
            "properties": {"email": "a@b.com", "firstname": "Ada", "company": "Co"},
        },
    )
    assert await CrmContact.filter(tenant_id=tenant.id, external_id="77").count() == 1
    row = await CrmContact.get(tenant_id=tenant.id, external_id="77")
    assert row.firstname == "Ada"


@pytest.mark.asyncio
async def test_webhook_signature_reject_and_accept(client, db):
    tenant = await Tenant.create(name="Hook Co", api_key="hook-key")
    await CrmConnection.create(
        tenant_id=tenant.id,
        provider="hubspot",
        hub_id="42",
        access_token="tok",
        refresh_token="ref",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )

    events = [
        {
            "subscriptionType": "contact.creation",
            "portalId": 42,
            "objectId": 909,
        }
    ]
    body = json.dumps(events).encode("utf-8")
    bad = client.post(
        "/crm/hubspot/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature": "deadbeef",
        },
    )
    assert bad.status_code == 401

    secret = "test-webhook-secret"
    signature = hashlib.sha256(secret.encode("utf-8") + body).hexdigest()

    contact_payload = {
        "id": "909",
        "properties": {
            "email": "hook@example.com",
            "firstname": "Hook",
            "company": "HookCo",
        },
    }

    async def fake_get(url, **kwargs):
        mock = AsyncMock()
        mock.status_code = 200
        mock.json = lambda: contact_payload
        return mock

    with patch("httpx.AsyncClient") as client_cls:
        instance = AsyncMock()
        instance.__aenter__.return_value = instance
        instance.__aexit__.return_value = None
        instance.get = fake_get
        client_cls.return_value = instance

        ok = client.post(
            "/crm/hubspot/webhook",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-HubSpot-Signature": signature,
            },
        )
    assert ok.status_code == 200
    assert ok.json()["processed"] == 1
    assert await CrmContact.get_or_none(tenant_id=tenant.id, external_id="909")


@pytest.mark.asyncio
async def test_sync_pipeline_leads_sets_crm_external_id(db):
    tenant = await Tenant.create(name="Sync Co", api_key="sync-key")
    user = await User.create(
        tenant_id=tenant.id, email="sync@example.com", hashed_password="x"
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS"},
        status=PipelineRunStatus.COMPLETED,
    )
    lead_repo = LeadRepository()
    leads = await lead_repo.bulk_create_or_update(
        run.id,
        [
            {
                "company_name": "Acme",
                "website": "https://acme.example",
                "tech_stack": [],
                "fit_score": 90,
                "flag": FlagColor.GREEN,
                "decision_maker": {"name": "Ada", "title": "CEO"},
            }
        ],
    )
    service = CrmService(
        lead_repo=lead_repo,
        provider=SandboxCrmProvider(bucket=str(tenant.id)),
    )
    result = await service.sync_pipeline_leads(
        tenant_id=tenant.id, pipeline_run_id=run.id
    )
    assert result["pushed"] == 1
    refreshed = await lead_repo.get_by_id(leads[0].id)
    assert refreshed is not None
    assert refreshed.crm_external_id
    assert refreshed.crm_external_id.startswith("sandbox_")
