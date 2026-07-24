import csv
import io
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from config.constants import FlagColor, PipelineRunStatus
from helpers.csv_helper import CSV_COLUMNS
from models import PipelineRun, Tenant, User
from repositories import LeadRepository, PipelineRunRepository
from services.crm_service import SandboxCrmProvider
from services.export_service import ExportService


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


def _signup(client: TestClient, email: str, name: str) -> str:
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


async def _seed_completed_run(
    *,
    tenant_name: str = "Export Co",
    api_key: str | None = None,
) -> tuple[Tenant, PipelineRun]:
    tenant = await Tenant.create(
        name=tenant_name,
        api_key=api_key or f"export-{time.time_ns()}",
    )
    user = await User.create(
        tenant_id=tenant.id,
        email=f"export-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS"},
        status=PipelineRunStatus.COMPLETED,
    )
    lead_repo = LeadRepository()
    await lead_repo.bulk_create_or_update(
        run.id,
        [
            {
                "company_name": "Acme SaaS",
                "website": "https://acme.example",
                "tech_stack": ["react", "stripe"],
                "recent_news": "Raised Series A",
                "decision_maker": {"name": "Ada", "title": "CEO"},
                "fit_score": 88,
                "flag": FlagColor.GREEN,
                "reasoning": "Strong ICP",
                "opener_line": "Saw Acme raise Series A.",
            },
            {
                "company_name": "Beta Cloud",
                "website": "https://beta.example",
                "tech_stack": ["next"],
                "recent_news": "Hiring GTM",
                "decision_maker": {"name": "Bea", "title": "VP Sales"},
                "fit_score": 55,
                "flag": FlagColor.YELLOW,
                "reasoning": "Borderline",
                "opener_line": "Noticed Beta hiring GTM.",
            },
            {
                "company_name": "Red Co",
                "website": "https://red.example",
                "tech_stack": [],
                "fit_score": 10,
                "flag": FlagColor.RED,
                "reasoning": "Mismatch",
            },
        ],
    )
    return tenant, run


@pytest.mark.asyncio
async def test_csv_opens_with_expected_columns(db):
    _tenant, run = await _seed_completed_run()
    csv_text = await ExportService(LeadRepository()).export_csv(
        tenant_id=run.tenant_id,
        pipeline_run_id=run.id,
    )
    reader = csv.DictReader(io.StringIO(csv_text))
    assert reader.fieldnames == list(CSV_COLUMNS)
    rows = list(reader)
    assert len(rows) == 3
    assert {row["company_name"] for row in rows} == {
        "Acme SaaS",
        "Beta Cloud",
        "Red Co",
    }
    acme = next(row for row in rows if row["company_name"] == "Acme SaaS")
    assert acme["flag"] == "green"
    assert "Series A" in acme["recent_news"]
    assert acme["opener_line"]


@pytest.mark.asyncio
async def test_crm_push_creates_sandbox_records(db):
    tenant, run = await _seed_completed_run(tenant_name="CRM Co")
    sandbox = SandboxCrmProvider(bucket=str(tenant.id))
    sandbox.clear()

    from services.crm_service import CrmService

    result = await CrmService(
        lead_repo=LeadRepository(),
        pipeline_repo=PipelineRunRepository(),
        provider=sandbox,
    ).push_to_crm(tenant_id=tenant.id, pipeline_run_id=run.id)

    assert result["pushed"] == 2  # green + yellow only
    records = sandbox.list_records()
    assert len(records) == 2
    assert {r["company_name"] for r in records} == {"Acme SaaS", "Beta Cloud"}
    assert all(r["id"].startswith("sandbox_") for r in records)


@pytest.mark.asyncio
async def test_export_running_pipeline_rejected_and_cross_tenant_404(client, db):
    token_a = _signup(client, f"exp-a-{time.time_ns()}@example.com", "Export A")
    token_b = _signup(client, f"exp-b-{time.time_ns()}@example.com", "Export B")

    tenant = await Tenant.create(name="Running Export", api_key=f"run-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"run-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    running = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS"},
        status=PipelineRunStatus.DISCOVERY,
    )

    # Wire the signup tenant's token to a completed/running check via service
    # using the signed-up user's pipeline: create as completed=False by force.
    with patch("tasks.run_pipeline.delay", lambda *_a, **_k: None):
        created = client.post(
            "/pipelines",
            headers=_auth(token_a),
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
    run = await PipelineRun.get(id=pipeline_id)
    run.status = PipelineRunStatus.DISCOVERY
    await run.save()

    rejected = client.get(
        f"/pipelines/{pipeline_id}/export/csv",
        headers=_auth(token_a),
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "VALIDATION_ERROR"

    rejected_crm = client.post(
        f"/pipelines/{pipeline_id}/export/crm",
        headers=_auth(token_a),
    )
    assert rejected_crm.status_code == 422

    missing = client.get(
        f"/pipelines/{pipeline_id}/export/csv",
        headers=_auth(token_b),
    )
    assert missing.status_code == 404
    assert running.id  # seeded for realism
