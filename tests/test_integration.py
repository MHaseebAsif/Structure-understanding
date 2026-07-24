"""
Full integration suite — intended to run against docker-compose.test.yml:

  docker compose -f docker-compose.test.yml up -d --wait
  $env:LEADFORGE_TEST_COMPOSE=1
  pytest tests/test_integration.py -v

External Search/LLM APIs are stubbed so the suite is deterministic without
live vendor credentials; Postgres + Redis always come from the test compose.
"""

from __future__ import annotations

import ast
import csv
import io
import json
import re
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from config.constants import YELLOW_THRESHOLD
from helpers.csv_helper import CSV_COLUMNS
from models import Lead, PipelineRun
from services.search_service import SearchResult, SearchService

ROOT = Path(__file__).resolve().parents[1]
ROUTES_DIR = ROOT / "routes"
TASKS_DIR = ROOT / "tasks"
SERVICES_DIR = ROOT / "services"

ICP_PAYLOAD = {
    "industry": "B2B SaaS",
    "company_size": "11-50",
    "location": "United States",
    "keywords": ["ai", "automation", "ops"],
    "target_count": 3,
}

POLL_TIMEOUT_SECONDS = 120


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


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _verify_otp(client: TestClient, *, email: str, pending_token: str) -> str:
    from tests.conftest import latest_otp_code

    response = client.post(
        "/auth/verify-otp",
        json={"pending_token": pending_token, "code": latest_otp_code(email)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["access_token"]
    return body["access_token"]


def _signup(client: TestClient, *, email: str, name: str) -> str:
    response = client.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": "password123"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pending_token"]
    return _verify_otp(client, email=email, pending_token=body["pending_token"])


def _login(client: TestClient, *, email: str) -> str:
    response = client.post(
        "/auth/login",
        json={"email": email, "password": "password123"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pending_token"]
    return _verify_otp(client, email=email, pending_token=body["pending_token"])


class _IntegrationSearchProvider:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        q = query.lower()
        if "ceo" in q or "founder" in q:
            return [
                SearchResult(
                    title="Ada Lovelace - CEO",
                    link="https://linkedin.com/in/ada",
                    snippet="CEO",
                )
            ]
        if "funding" in q or "raised" in q:
            return [
                SearchResult(
                    title="Raises Series A",
                    link="https://news.example/funding",
                    snippet="Raised $8M Series A",
                )
            ]
        if "news" in q:
            return [
                SearchResult(
                    title="Expands mid-market",
                    link="https://news.example/expand",
                    snippet="Opened Austin hub",
                )
            ]
        return [
            SearchResult(title="Acme SaaS", link="https://acme-saas.example"),
            SearchResult(title="Beta Cloud", link="https://beta-cloud.example"),
            SearchResult(title="Gamma AI", link="https://gamma-ai.example"),
            SearchResult(title="Delta Tools", link="https://delta-tools.example"),
        ][:num]


def _integration_llm():
    """Alternate strong/weak scores so green/yellow/red paths are exercised."""
    qual_n = {"n": 0}

    async def _invoke(system: str, user: str) -> str:
        system_l = system.lower()
        if "touch_1" in system_l or "sequences" in system_l:
            company = "Acme"
            for name in ("Acme SaaS", "Beta Cloud", "Gamma AI", "Acme", "Beta", "Gamma"):
                if name.lower() in user.lower():
                    company = name
                    break
            hook = "Series A"
            return json.dumps(
                {
                    "touch_1": {
                        "day": 1,
                        "channel": "email",
                        "subject": f"{company}: {hook}",
                        "body": f"Saw {company}'s {hook}. Curious about staffing vs tooling.",
                    },
                    "touch_2": {
                        "day": 3,
                        "channel": "email",
                        "subject": f"Re: {company}: {hook}",
                        "body": (
                            f"Following up on my note about {hook} at {company} — "
                            "not the same pitch, just which constraint is loudest?"
                        ),
                    },
                    "touch_3": {
                        "day": 7,
                        "channel": "email",
                        "subject": f"Last note — {company}",
                        "body": f"Closing the loop on {hook}. Happy to reconnect later.",
                    },
                }
            )
        if "opener" in system_l:
            return "Saw your Series A — how is delivery shaping up?"

        n = qual_n["n"]
        qual_n["n"] += 1
        # Strong, weak, strong → green/red/green (or yellow depending on weights).
        if n % 2 == 0:
            return json.dumps(
                {
                    "industry_score": 92,
                    "size_score": 88,
                    "signal_score": 85,
                    "decision_maker_score": 80,
                    "reasoning": "Strong ICP match for integration suite",
                }
            )
        return json.dumps(
            {
                "industry_score": 15,
                "size_score": 10,
                "signal_score": 5,
                "decision_maker_score": 0,
                "reasoning": "Weak ICP mismatch for integration suite",
            }
        )

    return _invoke


@contextmanager
def stub_external_agents():
    """Deterministic search + OpenAI stubs for the full LangGraph path."""
    llm = _integration_llm()
    search = SearchService(_IntegrationSearchProvider())
    with (
        patch(
            "services.search_service.build_search_service",
            return_value=search,
        ),
        patch(
            "services.agents.qualification_agent.default_claude_invoke",
            llm,
        ),
        patch(
            "services.agents.personalization_agent.default_claude_invoke",
            llm,
        ),
        patch(
            "services.agents.outreach_agent.default_claude_invoke",
            llm,
        ),
    ):
        yield


def _poll_until_completed(
    client: TestClient, token: str, pipeline_id: int, *, timeout: int = POLL_TIMEOUT_SECONDS
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        response = client.get(
            f"/pipelines/{pipeline_id}",
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("status") in {"completed", "failed"}:
            return last
        time.sleep(0.25)
    pytest.fail(
        f"Pipeline {pipeline_id} did not complete within {timeout}s; last={last}"
    )


def _assert_lead_quality(detail: dict[str, Any], leads: list[Lead]) -> None:
    assert leads, "expected leads to be created for a real ICP"
    for lead in leads:
        assert lead.fit_score is not None
        assert 0 <= int(lead.fit_score) <= 100
        assert lead.flag is not None

    by_id = {lead.id: lead for lead in leads}
    for summary in detail.get("leads") or []:
        lead = by_id[summary["id"]]
        flag = lead.flag.value if hasattr(lead.flag, "value") else str(lead.flag)
        if flag == "red":
            assert lead.opener_line is None
            assert lead.sequence is None
        else:
            # green / yellow qualify for personalization + outreach
            assert (lead.fit_score or 0) >= YELLOW_THRESHOLD
            assert lead.opener_line
            assert isinstance(lead.sequence, dict)
            assert set(lead.sequence) == {"touch_1", "touch_2", "touch_3"}
            for key in ("touch_1", "touch_2", "touch_3"):
                touch = lead.sequence[key]
                assert touch.get("subject")
                assert touch.get("body")
            assert (
                lead.sequence["touch_2"]["body"].strip().lower()
                != lead.sequence["touch_1"]["body"].strip().lower()
            )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_full_pipeline_signup_through_export_and_isolation(client, db):
    email_a = f"int-a-{time.time_ns()}@example.com"
    email_b = f"int-b-{time.time_ns()}@example.com"

    # 1) Signup → login → JWT
    token_a = _signup(client, email=email_a, name="Integration Tenant A")
    token_a_login = _login(client, email=email_a)
    assert token_a_login
    me = client.get("/auth/me", headers=_auth(token_a_login))
    assert me.status_code == 200
    assert me.json()["email"] == email_a

    # 2–7) Full pipeline for tenant A
    with stub_external_agents():
        created = client.post(
            "/pipelines",
            headers=_auth(token_a),
            json=ICP_PAYLOAD,
        )
    assert created.status_code == 201, created.text
    pipeline_id = created.json()["id"]

    detail = _poll_until_completed(client, token_a, pipeline_id)
    assert detail["status"] == "completed", detail

    leads = await Lead.filter(pipeline_run_id=pipeline_id).order_by("id")
    _assert_lead_quality(detail, list(leads))

    csv_resp = client.get(
        f"/pipelines/{pipeline_id}/export/csv",
        headers=_auth(token_a),
    )
    assert csv_resp.status_code == 200, csv_resp.text
    assert "text/csv" in csv_resp.headers.get("content-type", "")
    reader = csv.DictReader(io.StringIO(csv_resp.text))
    assert reader.fieldnames == list(CSV_COLUMNS)
    rows = list(reader)
    assert len(rows) == len(leads)

    cost_resp = client.get(
        f"/pipelines/{pipeline_id}/cost",
        headers=_auth(token_a),
    )
    assert cost_resp.status_code == 200, cost_resp.text
    cost = cost_resp.json()
    assert cost["pipeline_run_id"] == pipeline_id
    assert cost["estimated_usd"] > 0
    assert cost["calls"] >= 1

    # 8) Second tenant — full isolation
    token_b = _signup(client, email=email_b, name="Integration Tenant B")
    with stub_external_agents():
        created_b = client.post(
            "/pipelines",
            headers=_auth(token_b),
            json={**ICP_PAYLOAD, "target_count": 2},
        )
    assert created_b.status_code == 201, created_b.text
    pipeline_b = created_b.json()["id"]
    detail_b = _poll_until_completed(client, token_b, pipeline_b)
    assert detail_b["status"] == "completed"

    # Cross-tenant reads/exports must 404
    assert (
        client.get(f"/pipelines/{pipeline_id}", headers=_auth(token_b)).status_code
        == 404
    )
    assert (
        client.get(
            f"/pipelines/{pipeline_id}/export/csv", headers=_auth(token_b)
        ).status_code
        == 404
    )
    assert (
        client.get(f"/pipelines/{pipeline_id}/cost", headers=_auth(token_b)).status_code
        == 404
    )
    assert (
        client.get(f"/pipelines/{pipeline_b}", headers=_auth(token_a)).status_code
        == 404
    )

    leads_a = await Lead.filter(pipeline_run_id=pipeline_id)
    leads_b = await Lead.filter(pipeline_run_id=pipeline_b)
    assert leads_a
    assert leads_b
    assert {lead.id for lead in leads_a}.isdisjoint({lead.id for lead in leads_b})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_integration_repeatable_cleanup_leaves_no_leftover_state(client, db):
    """Running the happy path twice in one session must not leak/fail on leftovers."""

    async def _once(tag: str) -> int:
        email = f"repeat-{tag}-{time.time_ns()}@example.com"
        token = _signup(client, email=email, name=f"Repeat {tag}")
        with stub_external_agents():
            created = client.post(
                "/pipelines",
                headers=_auth(token),
                json={**ICP_PAYLOAD, "target_count": 2},
            )
        assert created.status_code == 201, created.text
        pipeline_id = created.json()["id"]
        detail = _poll_until_completed(client, token, pipeline_id)
        assert detail["status"] == "completed"
        return pipeline_id

    first = await _once("1")
    second = await _once("2")
    assert first != second
    assert await PipelineRun.all().count() >= 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_broken_agent_produces_clear_failure_not_silent_pass(client, db):
    """Deliberately break discovery — quality asserts must fail loudly."""
    email = f"broken-{time.time_ns()}@example.com"
    token = _signup(client, email=email, name="Broken Agent Co")

    async def _empty_discover(*_a, **_k):
        return []

    with (
        stub_external_agents(),
        patch(
            "services.agents.discovery_agent.discover_candidates",
            _empty_discover,
        ),
    ):
        created = client.post(
            "/pipelines",
            headers=_auth(token),
            json=ICP_PAYLOAD,
        )
    assert created.status_code == 201, created.text
    pipeline_id = created.json()["id"]
    detail = _poll_until_completed(client, token, pipeline_id)
    assert detail["status"] == "completed"

    leads = await Lead.filter(pipeline_run_id=pipeline_id)
    with pytest.raises(AssertionError, match="expected leads"):
        _assert_lead_quality(detail, list(leads))


# ---------------------------------------------------------------------------
# 9) Architecture boundary spot-checks
# ---------------------------------------------------------------------------


def _py_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if p.is_file())


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _imported_modules(source: str) -> set[str]:
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module)
    return names


@pytest.mark.integration
def test_architecture_routes_have_no_repository_or_sql():
    route_sql = re.compile(
        r"\b(SELECT|INSERT|UPDATE|DELETE|TRUNCATE|execute_query)\b",
        re.I,
    )
    for path in _py_files(ROUTES_DIR):
        if path.name == "__init__.py":
            continue
        source = _read(path)
        imported = _imported_modules(source)
        assert not any(
            name == "repositories"
            or name.startswith("repositories.")
            or name.endswith("Repository")
            for name in imported
        ), f"{path.name} must not import repositories"
        assert "Repository" not in source, f"{path.name} mentions Repository"
        assert not route_sql.search(source), f"{path.name} contains SQL"


@pytest.mark.integration
def test_architecture_routes_are_thin_service_orchestration():
    """Routes may parse DTOs + call services; no inline scoring/business rules."""
    banned_patterns = [
        re.compile(r"\bfit_score\s*="),
        re.compile(r"\bweighted_fit_score\b"),
        re.compile(r"\bbulk_create_or_update\b"),
        re.compile(r"\bChatOpenAI\b"),
        re.compile(r"\bTortoise\b"),
    ]
    for path in _py_files(ROUTES_DIR):
        if path.name == "__init__.py":
            continue
        source = _read(path)
        for pattern in banned_patterns:
            assert not pattern.search(source), (
                f"{path.name} looks like business logic / persistence: {pattern.pattern}"
            )
        # Must depend on a *Service (or SSE subscribe helper for streaming).
        assert (
            "Service" in source
            or "subscribe" in source
            or path.name == "auth.routes.py"
        )


@pytest.mark.integration
def test_architecture_tasks_never_import_repositories():
    for path in _py_files(TASKS_DIR):
        source = _read(path)
        imported = _imported_modules(source)
        assert not any(
            name == "repositories" or name.startswith("repositories.") for name in imported
        ), f"{path.name} must not import repositories"
        assert "Repository" not in source, f"{path.name} mentions Repository"


@pytest.mark.integration
def test_architecture_no_sql_outside_repositories():
    sql = re.compile(r"\b(execute_query|raw_sql|INSERT\s+INTO|SELECT\s+.+\s+FROM)\b", re.I)
    for path in _py_files(SERVICES_DIR):
        source = _read(path)
        for match in sql.finditer(source):
            line_start = source.rfind("\n", 0, match.start()) + 1
            line_end = source.find("\n", match.start())
            line = source[line_start:line_end if line_end != -1 else None]
            if line.strip().startswith("#"):
                continue
            pytest.fail(f"SQL-like usage outside repositories: {path}: {line.strip()}")

    for path in _py_files(ROOT / "tasks"):
        assert not sql.search(_read(path)), f"SQL in tasks: {path.name}"
