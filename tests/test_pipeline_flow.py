import pytest
from fastapi.testclient import TestClient

from models import AgentStepLog, PipelineRun


ICP_PAYLOAD = {
    "industry": "SaaS",
    "company_size": "11-50",
    "location": "United States",
    "keywords": ["b2b", "ai"],
    "target_count": 25,
}


@pytest.fixture
def client(db):
    from contextlib import asynccontextmanager

    from main import app

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    with TestClient(app) as test_client:
        yield test_client
    app.router.lifespan_context = original


def _signup(client: TestClient, email: str, name: str = "Tenant Co") -> str:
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
async def test_create_pipeline_creates_run_and_five_steps(client, db):
    token = _signup(client, "pipe-owner@example.com", name="Pipe Owner")

    response = client.post(
        "/pipelines",
        headers=_auth(token),
        json=ICP_PAYLOAD,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"]
    assert body["status"] == "pending"
    assert body["icp_input"]["target_count"] == 25

    run = await PipelineRun.get(id=body["id"])
    steps = await AgentStepLog.filter(pipeline_run_id=run.id).order_by("id")
    assert len(steps) == 6
    assert [s.agent_name for s in steps] == [
        "discovery",
        "enrichment",
        "relay",
        "qualification",
        "personalization",
        "outreach",
    ]
    # Eager Celery (test env) runs the placeholder inline → steps finish as done.
    assert all(s.status == "done" for s in steps)
    await run.refresh_from_db()
    assert run.status == "completed"


def test_create_pipeline_rejects_target_count_over_100_at_dto(client, db):
    token = _signup(client, "pipe-dto@example.com")
    payload = {**ICP_PAYLOAD, "target_count": 500}

    response = client.post(
        "/pipelines",
        headers=_auth(token),
        json=payload,
    )
    assert response.status_code == 422
    # FastAPI validation error shape (never a service-layer AppException).
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_get_pipeline_other_tenant_returns_404(client, db):
    owner_token = _signup(client, "pipe-a@example.com", name="Tenant A")
    other_token = _signup(client, "pipe-b@example.com", name="Tenant B")

    created = client.post(
        "/pipelines",
        headers=_auth(owner_token),
        json=ICP_PAYLOAD,
    )
    assert created.status_code == 201
    pipeline_id = created.json()["id"]

    response = client.get(
        f"/pipelines/{pipeline_id}",
        headers=_auth(other_token),
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert "pending" not in response.text  # do not leak the run payload
    assert "SaaS" not in response.text


@pytest.mark.asyncio
async def test_get_pipeline_own_tenant_returns_nested_detail(client, db):
    token = _signup(client, "pipe-detail@example.com", name="Detail Co")
    created = client.post(
        "/pipelines",
        headers=_auth(token),
        json=ICP_PAYLOAD,
    )
    assert created.status_code == 201
    pipeline_id = created.json()["id"]

    from config.constants import FlagColor
    from models import Lead

    await Lead.create(
        pipeline_run_id=pipeline_id,
        company_name="Nested Lead Inc",
        website="https://nested.example",
        tech_stack=["python"],
        fit_score=88,
        flag=FlagColor.GREEN,
    )

    response = client.get(
        f"/pipelines/{pipeline_id}",
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == pipeline_id
    assert body["icp_input"]["industry"] == "SaaS"
    assert len(body["agent_steps"]) == 6
    assert body["agent_steps"][0]["agent_name"] == "discovery"
    assert body["agent_steps"][0]["status"] == "done"
    assert len(body["leads"]) == 1
    assert body["leads"][0]["company_name"] == "Nested Lead Inc"
    assert body["leads"][0]["flag"] == "green"
