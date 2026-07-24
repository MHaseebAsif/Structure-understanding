"""Step 26 — GET /voice/commands audit trail (paginated, tenant-scoped)."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from config.constants import CompassCommandStatus
from repositories import CompassCommandLogRepository
from schemas.voice import VoiceIntentResponse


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


def _intent(
    *,
    industry: str | None = "SaaS",
    location: str | None = "US",
    target_count: int | None = 5,
) -> VoiceIntentResponse:
    missing = [
        name
        for name, value in (
            ("industry", industry),
            ("location", location),
            ("target_count", target_count),
        )
        if value is None
    ]
    return VoiceIntentResponse(
        industry=industry,
        company_size="11-50",
        location=location,
        keywords=["ai"],
        target_count=target_count,
        confidence=0.9 if not missing else 0.5,
        missing_fields=missing,
    )


def _override_voice(
    app,
    intent: VoiceIntentResponse,
    *,
    capability: str = "unrecognized",
    suggested_reply: str | None = None,
):
    from helpers import get_voice_service
    from schemas.voice import CompassIntentDecision

    if suggested_reply is None:
        if capability == "unrecognized":
            suggested_reply = "Sir, I'm not sure what you mean by that."
        elif intent.missing_fields:
            suggested_reply = (
                "Sir, I just need the "
                + ", ".join(intent.missing_fields)
                + " to run that."
            )
        else:
            suggested_reply = "Sir, on it — starting that now."

    mock = AsyncMock()
    mock.extract_intent = AsyncMock(return_value=intent)
    mock.compose_clarifying_reply = AsyncMock(
        side_effect=lambda **kw: (
            "Sir, I just need the " + ", ".join(kw["missing_fields"]) + " to run that."
        )
    )
    mock.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability=capability,
            industry=intent.industry,
            company_size=intent.company_size,
            location=intent.location,
            keywords=intent.keywords,
            target_count=intent.target_count,
            confidence=intent.confidence,
            suggested_reply=suggested_reply,
        )
    )
    app.dependency_overrides[get_voice_service] = lambda: mock
    return get_voice_service


@pytest.mark.asyncio
async def test_commands_list_mixed_statuses_newest_first(client, db, monkeypatch):
    from main import app

    monkeypatch.setattr("tasks.run_pipeline.delay", lambda *_a, **_k: None)
    token = _signup(
        client, f"audit-{time.time_ns()}@example.com", "Audit Tenant"
    )
    headers = _auth(token)

    # 1) unrecognized
    key = _override_voice(app, VoiceIntentResponse(confidence=0.1))
    try:
        r1 = client.post(
            "/voice/compass/command",
            headers=headers,
            json={"transcript": "tell me a joke"},
        )
        assert r1.status_code == 200
        assert r1.json()["status"] == "unrecognized"
    finally:
        app.dependency_overrides.pop(key, None)

    # 2) clarifying (missing target_count) — opens a multi-turn thread
    key = _override_voice(app, _intent(target_count=None), capability="run_pipeline")
    try:
        r2 = client.post(
            "/voice/compass/command",
            headers=headers,
            json={"transcript": "find me SaaS companies in the US"},
        )
        assert r2.status_code == 200
        assert r2.json()["status"] == "awaiting_clarification"
        assert "target_count" in r2.json()["spoken_reply"]
        thread_command_id = r2.json()["command_id"]
    finally:
        app.dependency_overrides.pop(key, None)

    # 3) follow-up reply completes the SAME thread (Compass must remember
    # the industry/location it already extracted in turn 2).
    key = _override_voice(app, _intent(target_count=3), capability="run_pipeline")
    try:
        r3 = client.post(
            "/voice/compass/command",
            headers=headers,
            json={"transcript": "3 please"},
        )
        assert r3.status_code == 200
        assert r3.json()["status"] == "in_progress"
        assert r3.json()["pipeline_run_id"] is not None
        assert r3.json()["command_id"] == thread_command_id
    finally:
        app.dependency_overrides.pop(key, None)

    listed = client.get("/voice/commands", headers=headers)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    # The clarify + follow-up turns resolve onto the same command log row —
    # only 2 distinct commands were ever issued (the joke, and the pipeline).
    assert body["total"] == 2
    assert body["offset"] == 0
    assert body["limit"] == 20
    assert len(body["commands"]) == 2

    # Newest first — the pipeline thread was posted last.
    statuses = [c["status"] for c in body["commands"]]
    assert statuses[0] == "in_progress"
    assert "unrecognized" in statuses

    by_status = {c["status"]: c for c in body["commands"]}
    assert by_status["unrecognized"]["matched_capability"] is None
    assert by_status["unrecognized"]["transcript"] == "tell me a joke"
    assert by_status["in_progress"]["matched_capability"] == "run_pipeline"
    assert by_status["in_progress"]["pipeline_run_id"] is not None
    assert by_status["in_progress"]["created_at"]
    # created_at descending
    created = [c["created_at"] for c in body["commands"]]
    assert created == sorted(created, reverse=True)


@pytest.mark.asyncio
async def test_commands_pagination(client, db):
    from models import Tenant, User

    token = _signup(
        client, f"page-{time.time_ns()}@example.com", "Page Tenant"
    )
    headers = _auth(token)

    # Seed rows directly for stable pagination math.
    tenant = await Tenant.filter(name="Page Tenant").first()
    user = await User.filter(tenant_id=tenant.id).first()
    assert tenant is not None and user is not None

    repo = CompassCommandLogRepository()
    for i in range(5):
        await repo.create(
            tenant_id=tenant.id,
            user_id=user.id,
            transcript=f"command number {i}",
            status=CompassCommandStatus.UNRECOGNIZED,
            status_history=[{"status": "unrecognized", "at": f"t{i}"}],
            matched_capability=None,
        )

    page1 = client.get("/voice/commands?offset=0&limit=2", headers=headers)
    assert page1.status_code == 200
    b1 = page1.json()
    assert b1["total"] == 5
    assert b1["offset"] == 0
    assert b1["limit"] == 2
    assert len(b1["commands"]) == 2

    page2 = client.get("/voice/commands?offset=2&limit=2", headers=headers)
    b2 = page2.json()
    assert b2["total"] == 5
    assert b2["offset"] == 2
    assert len(b2["commands"]) == 2

    page3 = client.get("/voice/commands?offset=4&limit=2", headers=headers)
    b3 = page3.json()
    assert len(b3["commands"]) == 1

    ids_all = (
        [c["id"] for c in b1["commands"]]
        + [c["id"] for c in b2["commands"]]
        + [c["id"] for c in b3["commands"]]
    )
    assert len(ids_all) == len(set(ids_all)) == 5


@pytest.mark.asyncio
async def test_commands_cross_tenant_isolation(client, db, monkeypatch):
    from main import app

    monkeypatch.setattr("tasks.run_pipeline.delay", lambda *_a, **_k: None)

    token_a = _signup(client, f"a-{time.time_ns()}@example.com", "Tenant A")
    token_b = _signup(client, f"b-{time.time_ns()}@example.com", "Tenant B")

    key = _override_voice(app, VoiceIntentResponse(confidence=0.1))
    try:
        a_cmd = client.post(
            "/voice/compass/command",
            headers=_auth(token_a),
            json={"transcript": "tenant A private joke request"},
        )
        assert a_cmd.status_code == 200
        b_cmd = client.post(
            "/voice/compass/command",
            headers=_auth(token_b),
            json={"transcript": "tenant B private joke request"},
        )
        assert b_cmd.status_code == 200
    finally:
        app.dependency_overrides.pop(key, None)

    list_a = client.get("/voice/commands", headers=_auth(token_a)).json()
    list_b = client.get("/voice/commands", headers=_auth(token_b)).json()

    assert list_a["total"] >= 1
    assert list_b["total"] >= 1
    transcripts_a = {c["transcript"] for c in list_a["commands"]}
    transcripts_b = {c["transcript"] for c in list_b["commands"]}
    assert "tenant A private joke request" in transcripts_a
    assert "tenant B private joke request" not in transcripts_a
    assert "tenant B private joke request" in transcripts_b
    assert "tenant A private joke request" not in transcripts_b

    ids_a = {c["id"] for c in list_a["commands"]}
    ids_b = {c["id"] for c in list_b["commands"]}
    assert ids_a.isdisjoint(ids_b)
