"""Step 23 — capability registry match logic + FastAPI route coverage."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from config.capabilities import (
    CAPABILITIES,
    VOICE_EXCLUDED_ROUTES,
    CapabilityEntry,
    normalize_fastapi_route,
)
from main import app
from services import CapabilityRegistryService, build_capability_registry_service


@pytest.fixture
def client(db):
    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    with TestClient(app) as test_client:
        yield test_client
    app.router.lifespan_context = original


def _iter_api_routes(routes) -> Iterator[APIRoute]:
    """Walk FastAPI routes including nested ``_IncludedRouter`` wrappers."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _iter_api_routes(route.original_router.routes)
        elif hasattr(route, "routes"):
            yield from _iter_api_routes(route.routes)


def test_clear_command_matches_run_pipeline_with_fields():
    registry = build_capability_registry_service()
    match = registry.match(
        {
            "transcript": "find me 20 Shopify skincare brands",
            "industry": "skincare",
            "location": "US",
            "target_count": 20,
            "keywords": ["Shopify"],
        }
    )
    assert match is not None
    assert match.key == "run_pipeline"
    assert match.missing_fields == []
    assert match.filled_fields["target_count"] == 20


def test_missing_required_field_still_matches_run_pipeline():
    registry = build_capability_registry_service()
    match = registry.match(
        {
            "transcript": "find me Shopify skincare brands",
            "industry": "skincare",
            "location": "US",
            "target_count": None,
            "keywords": ["Shopify"],
        }
    )
    assert match is not None
    assert match.key == "run_pipeline"
    assert "target_count" in match.missing_fields
    assert "industry" not in match.missing_fields


def test_joke_returns_none_not_false_positive():
    registry = build_capability_registry_service()
    assert registry.match({"transcript": "tell me a joke"}) is None


def test_new_capability_matched_without_compass_changes():
    dummy: CapabilityEntry = {
        "key": "brew_coffee",
        "description": "Makes coffee",
        "trigger_examples": ["brew coffee", "make me coffee"],
        "required_fields": [],
        "handler": "demo.noop",
        "maps_to_route": "POST /demo/coffee",
    }
    registry = CapabilityRegistryService(capabilities=[*CAPABILITIES, dummy])
    match = registry.match({"transcript": "please brew coffee now"})
    assert match is not None
    assert match.key == "brew_coffee"


def test_what_can_you_do_uses_live_registry():
    dummy: CapabilityEntry = {
        "key": "brew_coffee",
        "description": "Makes coffee for demos",
        "trigger_examples": ["brew coffee"],
        "required_fields": [],
        "handler": "demo.noop",
        "maps_to_route": "POST /demo/coffee",
    }
    registry = CapabilityRegistryService(capabilities=[*CAPABILITIES, dummy])
    spoken = registry.describe_for_speech()
    assert "brew_coffee" in spoken
    assert "Makes coffee for demos" in spoken
    keys = {item["key"] for item in registry.list_descriptions()}
    assert "brew_coffee" in keys
    assert "run_pipeline" in keys


def _covered_routes() -> set[str]:
    covered: set[str] = set()
    for entry in CAPABILITIES:
        method, _, path = entry["maps_to_route"].partition(" ")
        covered.add(normalize_fastapi_route(method, path))
    return covered


def _uncovered_routes(application: FastAPI) -> list[str]:
    covered = _covered_routes()
    missing: list[str] = []
    for route in _iter_api_routes(application.routes):
        for method in route.methods or []:
            if method in {"HEAD", "OPTIONS"}:
                continue
            key = normalize_fastapi_route(method, route.path)
            if key in VOICE_EXCLUDED_ROUTES:
                continue
            if key not in covered:
                missing.append(key)
    return missing


def test_every_non_excluded_route_has_capability():
    missing = _uncovered_routes(app)
    assert missing == [], f"Routes missing capability maps_to_route: {missing}"


def test_coverage_fails_when_new_route_lacks_capability():
    throwaway = APIRouter()

    @throwaway.get("/__throwaway_no_capability__")
    async def _throwaway() -> dict[str, str]:
        return {"ok": "yes"}

    app.include_router(throwaway)
    try:
        missing = _uncovered_routes(app)
        assert "GET /__throwaway_no_capability__" in missing
    finally:
        app.router.routes = [
            r
            for r in app.router.routes
            if not (
                hasattr(r, "original_router")
                and any(
                    isinstance(child, APIRoute)
                    and child.path == "/__throwaway_no_capability__"
                    for child in r.original_router.routes
                )
            )
            and not (
                isinstance(r, APIRoute) and r.path == "/__throwaway_no_capability__"
            )
        ]


def _signup(client, email: str, name: str = "Cap Tenant") -> str:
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
async def test_new_routes_via_api(client, db, monkeypatch):
    token = _signup(client, f"cap-{time.time_ns()}@example.com")
    headers = _auth(token)

    # Keep the run pending so cancel can succeed (no Celery execution).
    monkeypatch.setattr(
        "tasks.run_pipeline.delay",
        lambda *_args, **_kwargs: None,
    )

    created = client.post(
        "/pipelines",
        headers=headers,
        json={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 1,
            "force_empty_candidates": True,
        },
    )
    assert created.status_code == 201, created.text
    pipeline_id = created.json()["id"]

    listed = client.get("/pipelines", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == pipeline_id for item in listed.json())

    cancelled = client.post(f"/pipelines/{pipeline_id}/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

    leads = client.get(
        f"/pipelines/{pipeline_id}/leads?sort=fit_score", headers=headers
    )
    assert leads.status_code == 200
    assert isinstance(leads.json(), list)

    filtered = client.get(
        f"/pipelines/{pipeline_id}/leads?flag=green", headers=headers
    )
    assert filtered.status_code == 200

    missing_lead = client.get("/leads/999999", headers=headers)
    assert missing_lead.status_code == 404

    quota = client.get("/tenant/quota", headers=headers)
    assert quota.status_code == 200
    body = quota.json()
    assert "runs_today" in body
    assert "daily_limit" in body
    assert "concurrent_limit" in body

    caps = client.get("/voice/capabilities", headers=headers)
    assert caps.status_code == 200
    assert "run_pipeline" in {c["key"] for c in caps.json()["capabilities"]}
    assert "brew_coffee" not in caps.json()["spoken"]  # live default registry

    history = client.get("/voice/commands", headers=headers)
    assert history.status_code == 200
    assert history.json()["commands"] == []


def test_match_list_capabilities_for_compass_question():
    registry = build_capability_registry_service()
    match = registry.match({"transcript": "what can you do, Compass?"})
    assert match is not None
    assert match.key == "list_capabilities"


@pytest.mark.asyncio
async def test_voice_match_then_service_parity_for_new_routes(client, db, monkeypatch):
    """
    Spoken path until Step 24 Compass dispatch: match capability, then call
    the same service method the HTTP route uses — results must agree.
    """
    from services import (
        LeadService,
        PipelineService,
        TenantService,
        build_capability_registry_service,
    )
    from repositories import (
        AgentStepLogRepository,
        LeadRepository,
        PipelineRunRepository,
    )

    token = _signup(client, f"cap-voice-{time.time_ns()}@example.com")
    headers = _auth(token)
    monkeypatch.setattr("tasks.run_pipeline.delay", lambda *_a, **_k: None)

    created = client.post(
        "/pipelines",
        headers=headers,
        json={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 1,
            "force_empty_candidates": True,
        },
    )
    pipeline_id = created.json()["id"]
    tenant_id = (
        await PipelineRunRepository().get_by_id(pipeline_id)
    ).tenant_id

    registry = build_capability_registry_service()
    pipeline_svc = PipelineService(
        pipeline_repo=PipelineRunRepository(),
        step_log_repo=AgentStepLogRepository(),
    )
    lead_svc = LeadService(
        lead_repo=LeadRepository(),
        pipeline_repo=PipelineRunRepository(),
    )
    tenant_svc = TenantService()

    # list_recent_pipelines
    match = registry.match({"transcript": "list my pipelines"})
    assert match is not None and match.key == "list_recent_pipelines"
    via_voice = await pipeline_svc.list_pipelines(tenant_id)
    via_http = client.get("/pipelines", headers=headers).json()
    assert [p.id for p in via_voice] == [p["id"] for p in via_http]

    # check_quota_status
    match = registry.match({"transcript": "how's my quota"})
    assert match is not None and match.key == "check_quota_status"
    via_voice_q = await tenant_svc.get_quota(tenant_id)
    via_http_q = client.get("/tenant/quota", headers=headers).json()
    assert via_voice_q["daily_limit"] == via_http_q["daily_limit"]

    # Seed a lead for detail / reenrich / list
    lead = await LeadRepository().bulk_create_or_update(
        pipeline_id,
        [
            {
                "company_name": "Acme Skin",
                "website": "https://acme.example",
                "tech_stack": ["shopify"],
                "fit_score": 88,
                "flag": "green",
                "reasoning": "strong fit",
                "opener_line": "Loved your latest launch",
            }
        ],
    )
    lead_id = lead[0].id

    match = registry.match(
        {
            "transcript": "read my top leads",
            "pipeline_id": pipeline_id,
        }
    )
    assert match is not None and match.key == "read_top_leads"
    via_voice_leads = await lead_svc.list_pipeline_leads(
        tenant_id=tenant_id, pipeline_id=pipeline_id, sort="fit_score"
    )
    via_http_leads = client.get(
        f"/pipelines/{pipeline_id}/leads?sort=fit_score", headers=headers
    ).json()
    assert via_voice_leads[0].id == via_http_leads[0]["id"]

    match = registry.match(
        {"transcript": "tell me about this lead", "lead_id": lead_id}
    )
    assert match is not None and match.key == "get_lead_detail"
    via_voice_detail = await lead_svc.get_lead_detail(
        tenant_id=tenant_id, lead_id=lead_id
    )
    via_http_detail = client.get(f"/leads/{lead_id}", headers=headers).json()
    assert via_voice_detail.id == via_http_detail["id"]
    assert via_voice_detail.company_name == via_http_detail["company_name"]

    # cancel_pipeline
    match = registry.match(
        {"transcript": "cancel my pipeline", "pipeline_id": pipeline_id}
    )
    assert match is not None and match.key == "cancel_pipeline"
    via_voice_cancel = await pipeline_svc.cancel_pipeline(pipeline_id, tenant_id)
    assert via_voice_cancel.status == "cancelled"
    via_http_get = client.get(f"/pipelines/{pipeline_id}", headers=headers).json()
    assert via_http_get["status"] == "cancelled"
