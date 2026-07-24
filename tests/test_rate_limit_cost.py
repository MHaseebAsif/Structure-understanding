import json
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from config.constants import AGENT_NAMES, PipelineRunStatus
from config.settings import get_settings
from helpers.cost_tracker_helper import clear_cost, get_cost_summary, record_token_usage
from middleware.rate_limit_middleware import PipelineRateLimiter
from models import PipelineRun, Tenant, User
from repositories import AgentStepLogRepository, PipelineRunRepository
from services.agents.graph import invoke_pipeline_graph
from services.search_service import SearchResult, SearchService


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


def _signup(client: TestClient, email: str) -> str:
    from tests.conftest import latest_otp_code

    response = client.post(
        "/auth/signup",
        json={"name": "Limit Co", "email": email, "password": "password123"},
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
async def test_sixth_concurrent_run_rejected(client, db):
    token = _signup(client, f"limit-{time.time_ns()}@example.com")
    # Prevent eager Celery from completing runs (keeps concurrent slots open).
    with patch("tasks.run_pipeline.delay", lambda *_a, **_k: None):
        ids = []
        for _i in range(5):
            response = client.post(
                "/pipelines",
                headers=_auth(token),
                json={
                    "industry": "SaaS",
                    "company_size": "11-50",
                    "location": "US",
                    "keywords": ["ai"],
                    "target_count": 1,
                    "force_empty_candidates": True,
                },
            )
            assert response.status_code == 201, response.text
            ids.append(response.json()["id"])

        sixth = client.post(
            "/pipelines",
            headers=_auth(token),
            json={
                "industry": "SaaS",
                "company_size": "11-50",
                "location": "US",
                "keywords": ["ai"],
                "target_count": 1,
                "force_empty_candidates": True,
            },
        )
    assert sixth.status_code == 429
    assert sixth.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"

    run = await PipelineRun.get(id=ids[0])
    limiter = PipelineRateLimiter()
    limiter.reset(run.tenant_id)


@pytest.mark.asyncio
async def test_pipeline_cost_endpoint_nonzero_after_run(db, client):
    token = _signup(client, f"cost-{time.time_ns()}@example.com")

    async def llm(system: str, user: str) -> str:
        if "touch_1" in system.lower() or "sequences" in system.lower():
            return json.dumps(
                {
                    "touch_1": {
                        "day": 1,
                        "channel": "email",
                        "subject": "Hi",
                        "body": "Saw your Series A momentum today.",
                    },
                    "touch_2": {
                        "day": 3,
                        "channel": "email",
                        "subject": "Re: Hi",
                        "body": "Following up on my note about Series A.",
                    },
                    "touch_3": {
                        "day": 7,
                        "channel": "email",
                        "subject": "Bye",
                        "body": "Closing the loop on Series A.",
                    },
                }
            )
        if "opener" in system.lower():
            return "Saw your Series A — how is delivery shaping up?"
        return json.dumps(
            {
                "industry_score": 90,
                "size_score": 85,
                "signal_score": 80,
                "decision_maker_score": 75,
                "reasoning": "Strong",
            }
        )

    class _Search:
        async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
            return [SearchResult(title="Acme", link="https://acme.example")][:num]

    tenant = await Tenant.create(name="Cost API", api_key=f"cost-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"cost-api-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 1,
        },
        status=PipelineRunStatus.PENDING,
    )
    step_repo = AgentStepLogRepository()
    await step_repo.bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )
    clear_cost(run.id)

    await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=tenant.id,
        icp=run.icp_input,
        step_log_repo=step_repo,
        pipeline_repo=PipelineRunRepository(),
        search_service=SearchService(_Search()),
        llm_invoke=llm,
    )

    summary = get_cost_summary(run.id)
    assert summary["estimated_usd"] > 0
    assert summary["calls"] >= 1

    # Authenticated cost endpoint for the same tenant user created via signup can't
    # see this run (different tenant). Seed a token that maps to this tenant by
    # temporarily exposing via login path is hard — call service-level endpoint
    # through a known run owned by the signed-up tenant instead.
    with patch("tasks.run_pipeline.delay", lambda *_a, **_k: None):
        created = client.post(
            "/pipelines",
            headers=_auth(token),
            json={
                "industry": "SaaS",
                "company_size": "11-50",
                "location": "US",
                "keywords": ["ai"],
                "target_count": 1,
                "force_empty_candidates": True,
            },
        )
    assert created.status_code == 201
    owned_id = created.json()["id"]
    record_token_usage(owned_id, input_tokens=1200, output_tokens=400, agent="qualification")

    cost_resp = client.get(
        f"/pipelines/{owned_id}/cost",
        headers=_auth(token),
    )
    assert cost_resp.status_code == 200, cost_resp.text
    body = cost_resp.json()
    assert body["estimated_usd"] > 0
    assert body["calls"] >= 1


@pytest.mark.asyncio
async def test_lowered_cost_ceiling_halts_mid_pipeline(db, monkeypatch):
    monkeypatch.setenv("COST_CEILING_USD", "0.0001")
    get_settings.cache_clear()

    tenant = await Tenant.create(name="Ceiling Co", api_key=f"ceil-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"ceil-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 2,
        },
        status=PipelineRunStatus.PENDING,
    )
    step_repo = AgentStepLogRepository()
    await step_repo.bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )
    clear_cost(run.id)
    # Pre-load enough usage that the next LLM call trips the tiny ceiling.
    record_token_usage(run.id, input_tokens=50_000, output_tokens=20_000)

    calls = {"n": 0}

    async def llm(system: str, user: str) -> str:
        calls["n"] += 1
        return json.dumps(
            {
                "industry_score": 90,
                "size_score": 85,
                "signal_score": 80,
                "decision_maker_score": 75,
                "reasoning": "Strong",
            }
        )

    class _Search:
        async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
            return [
                SearchResult(title="Acme", link="https://acme.example"),
                SearchResult(title="Beta", link="https://beta.example"),
            ][:num]

    await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=tenant.id,
        icp=run.icp_input,
        step_log_repo=step_repo,
        pipeline_repo=PipelineRunRepository(),
        search_service=SearchService(_Search()),
        llm_invoke=llm,
    )

    await run.refresh_from_db()
    assert run.status == PipelineRunStatus.FAILED
    assert run.failure_reason == "cost_ceiling_exceeded"
    # Halted before/during qualification LLM work — little or no successful scoring.
    assert calls["n"] == 0

    get_settings.cache_clear()
