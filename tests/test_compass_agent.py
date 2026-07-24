"""Step 24 — Compass orchestrator: ack, clarify, unrecognized, narration."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from config.constants import CompassCommandStatus, FlagColor
from models import AgentStepLog, CompassCommandLog, Lead, PipelineRun
from repositories import CompassCommandLogRepository
from schemas.voice import CompassIntentDecision, VoiceIntentResponse
import httpx

from services.agents.compass_agent import narration_line
from services import build_compass_agent
from services.capability_registry_service import CapabilityRegistryService
from services.tts_service import TtsService, clear_tts_store

_FAKE_MP3 = b"\xff\xfb\x90\x00" + b"\x00" * 32


def _working_tts() -> TtsService:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=_FAKE_MP3)
    )
    return TtsService(
        api_key="test-key",
        default_voice_id="test-voice",
        http_client=httpx.AsyncClient(transport=transport),
    )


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
        json={"name": "Compass Co", "email": email, "password": "password123"},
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
    industry: str | None = "skincare",
    location: str | None = "US",
    target_count: int | None = 20,
    company_size: str | None = "11-50",
    keywords: list[str] | None = None,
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
        company_size=company_size,
        location=location,
        keywords=keywords or ["Shopify"],
        target_count=target_count,
        confidence=0.9 if not missing else 0.55,
        missing_fields=missing,
        clarifying_question=None,
    )


def _decision(
    *,
    capability: str = "run_pipeline",
    industry: str | None = "skincare",
    location: str | None = "US",
    target_count: int | None = 20,
    company_size: str | None = "11-50",
    keywords: list[str] | None = None,
    confidence: float = 0.9,
    suggested_reply: str | None = "Sir, on it — starting that now.",
) -> CompassIntentDecision:
    return CompassIntentDecision(
        capability=capability,
        industry=industry,
        company_size=company_size,
        location=location,
        keywords=keywords or ["Shopify"],
        target_count=target_count,
        confidence=confidence,
        suggested_reply=suggested_reply,
    )


def _stub_clarify(*, capability_key, known_fields, missing_fields):
    return f"Sir, I still need {', '.join(missing_fields)}."


@pytest.mark.parametrize(
    ("payload", "expected_substring"),
    [
        (
            {"agent": "discovery", "status": "running"},
            "Scout to find matching companies",
        ),
        (
            {"agent": "discovery", "status": "done", "count": 12},
            "Scout found 12 companies",
        ),
        (
            {"agent": "enrichment", "status": "done"},
            "Atlas finished enrichment",
        ),
        (
            {
                "agent": "qualification",
                "status": "done",
                "count": 10,
                "green_count": 4,
            },
            "Sage scored 10 leads, 4 came back green",
        ),
        (
            {"agent": "personalization", "status": "done"},
            "Muse finished the personalized openers",
        ),
        (
            {"agent": "outreach", "status": "done", "count": 4},
            "Echo has completed the sequences",
        ),
        (
            {"agent": "enrichment", "status": "failed"},
            "ran into an issue and I've logged it",
        ),
    ],
)
def test_narration_lines_use_personas(payload, expected_substring):
    line = narration_line(payload)
    assert line is not None
    assert expected_substring in line


@pytest.mark.asyncio
async def test_complete_command_acks_fast_and_starts_pipeline(db):
    from models import Tenant, User

    tenant = await Tenant.create(name="Fast Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"fast-{time.time_ns()}@example.com",
        hashed_password="hash",
    )

    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.extract_intent = AsyncMock(
        return_value=_intent(
            industry="skincare",
            location="US",
            target_count=5,
            keywords=["Shopify"],
        )
    )
    voice.route_capability = AsyncMock(
        return_value=_decision(
            industry="skincare",
            location="US",
            target_count=5,
            keywords=["Shopify"],
        )
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    started = time.perf_counter()
    response = await agent.dispatch(
        "find me 5 Shopify skincare brands in the US",
        tenant,
        user,
    )
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0, elapsed
    assert response.status == CompassCommandStatus.IN_PROGRESS.value
    assert "on it" in response.spoken_reply.lower()
    assert response.pipeline_run_id is not None

    run_id = int(response.pipeline_run_id)
    # Wait for deferred Celery eager task to land.
    deadline = time.time() + 10
    run = await PipelineRun.get(id=run_id)
    while run.status == "pending" and time.time() < deadline:
        await asyncio.sleep(0.1)
        await run.refresh_from_db()
    assert run.status != "pending"

    steps = await AgentStepLog.filter(pipeline_run_id=run_id)
    assert len(steps) == 6

    log = await CompassCommandLog.get(id=response.command_id)
    history = [entry["status"] for entry in (log.status_history or [])]
    assert history[0] == "received"
    assert "acknowledged" in history
    assert "dispatched" in history
    assert "in_progress" in history


@pytest.mark.asyncio
async def test_incomplete_command_clarifies_without_dispatch(db):
    from models import Tenant, User

    tenant = await Tenant.create(name="Clarify Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"clarify-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.extract_intent = AsyncMock(
        return_value=_intent(target_count=None, industry="skincare", location="US")
    )
    voice.route_capability = AsyncMock(
        return_value=_decision(
            target_count=None,
            industry="skincare",
            location="US",
            suggested_reply="Sir, I just need the target_count to run that.",
        )
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    before_runs = await PipelineRun.all().count()
    before_steps = await AgentStepLog.all().count()

    response = await agent.dispatch(
        "find me Shopify skincare brands",
        tenant,
        user,
    )

    assert response.status == CompassCommandStatus.AWAITING_CLARIFICATION.value
    assert "target_count" in response.spoken_reply
    assert response.pipeline_run_id is None
    assert await PipelineRun.all().count() == before_runs
    assert await AgentStepLog.all().count() == before_steps

    log = await CompassCommandLog.get(id=response.command_id)
    assert log.status == CompassCommandStatus.AWAITING_CLARIFICATION
    assert log.matched_capability == "run_pipeline"
    assert log.pending_action == {
        "action": "fill_capability_fields",
        "capability": "run_pipeline",
        "filled_fields": {
            "industry": "skincare",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["Shopify"],
        },
        "conversation": ["find me Shopify skincare brands"],
    }
    assert "unrecognized" not in [h["status"] for h in log.status_history]


@pytest.mark.asyncio
async def test_multiturn_clarification_accumulates_across_calls(db):
    """
    The exact real-world regression this fix targets: "make a new pipeline
    of sports bikes" -> Compass asks for location -> user says just
    "Pakistan" -> Compass asks for count -> user says "Atleast 20 leads".
    Each reply must be merged with everything already known, not treated as
    a brand-new, context-free command.
    """
    from models import Tenant, User

    tenant = await Tenant.create(name="Memory Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"memory-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.route_capability = AsyncMock(
        side_effect=[
            _decision(
                industry="sports bikes",
                location=None,
                target_count=None,
                suggested_reply="Sir, which location should I target?",
            ),
            _decision(
                industry="sports bikes",
                location="Pakistan",
                target_count=None,
                suggested_reply="Got it, Pakistan. How many leads should I find?",
            ),
            _decision(
                industry="sports bikes",
                location="Pakistan",
                target_count=20,
                suggested_reply="Sir, on it — starting that now.",
            ),
        ]
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    before_runs = await PipelineRun.all().count()

    r1 = await agent.dispatch("make a new pipeline of sports bikes", tenant, user)
    assert r1.status == CompassCommandStatus.AWAITING_CLARIFICATION.value
    assert r1.pipeline_run_id is None

    r2 = await agent.dispatch("Pakistan", tenant, user)
    assert r2.status == CompassCommandStatus.AWAITING_CLARIFICATION.value
    assert r2.command_id == r1.command_id
    log_mid = await CompassCommandLog.get(id=r2.command_id)
    assert log_mid.pending_action["filled_fields"]["location"] == "Pakistan"
    assert log_mid.pending_action["filled_fields"]["industry"] == "sports bikes"

    r3 = await agent.dispatch("Atleast 20 leads", tenant, user)
    assert r3.status == CompassCommandStatus.IN_PROGRESS.value
    assert r3.command_id == r1.command_id
    assert r3.pipeline_run_id is not None
    assert await PipelineRun.all().count() == before_runs + 1

    run = await PipelineRun.get(id=int(r3.pipeline_run_id))
    assert run.icp_input["industry"] == "sports bikes"
    assert run.icp_input["location"] == "Pakistan"
    assert run.icp_input["target_count"] == 20


@pytest.mark.asyncio
async def test_clarification_pivot_to_unrelated_command_starts_fresh(db):
    """If the user abandons a partially-answered request and clearly asks for
    something else entirely, that should become its own new command instead
    of being force-merged into the stale request's fields."""
    from models import Tenant, User

    tenant = await Tenant.create(name="Pivot Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"pivot-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    pivot_decision = _decision(
        capability="list_recent_pipelines",
        industry=None,
        location=None,
        target_count=None,
        confidence=0.9,
        suggested_reply="Sir, pulling your recent runs.",
    )
    voice.route_capability = AsyncMock(
        side_effect=[
            _decision(
                capability="run_pipeline",
                industry="sports bikes",
                location=None,
                target_count=None,
                suggested_reply="Sir, which location should I target?",
            ),
            # First call inside _resolve_clarification: the model recognizes
            # this as an unrelated pivot.
            pivot_decision,
            # dispatch() then falls through and re-routes fresh for the new
            # command (mirrors the real, non-mocked router being called
            # twice: once with stale context, once clean).
            pivot_decision,
        ]
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    r1 = await agent.dispatch("make a new pipeline of sports bikes", tenant, user)
    assert r1.status == CompassCommandStatus.AWAITING_CLARIFICATION.value

    r2 = await agent.dispatch("actually, list my pipelines", tenant, user)
    assert r2.command_id != r1.command_id
    assert r2.status != CompassCommandStatus.AWAITING_CLARIFICATION.value

    old_log = await CompassCommandLog.get(id=r1.command_id)
    assert old_log.status == CompassCommandStatus.COMPLETED
    assert old_log.pending_action is None


@pytest.mark.asyncio
async def test_dispatch_proactively_announces_finished_pipeline_unprompted(db):
    """
    A pipeline that finished in the background (narrated via SSE, or just
    completed while the user wasn't actively chatting) must be surfaced the
    very next time Compass replies — the user shouldn't have to separately
    ask "is it done yet" to learn about it.
    """
    from models import Tenant, User

    tenant = await Tenant.create(name="Catchup Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"catchup-{time.time_ns()}@example.com",
        hashed_password="hash",
    )

    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "fintech", "location": "US", "target_count": 10},
        status="completed",
    )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Acme Fintech",
        website="https://acme.example",
        tech_stack=[],
        flag=FlagColor.GREEN,
    )
    finished_log = await CompassCommandLog.create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me fintech companies",
        status=CompassCommandStatus.COMPLETED,
        pipeline_run_id=run.id,
        status_history=[{"status": "completed", "at": "t0"}],
    )

    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.route_capability = AsyncMock(
        return_value=_decision(
            capability="list_capabilities",
            industry=None,
            location=None,
            target_count=None,
            confidence=0.9,
            suggested_reply="Sir, here's what I can do.",
        )
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    r1 = await agent.dispatch("what can you do", tenant, user)
    assert "fintech" in r1.spoken_reply
    assert "1 leads" in r1.spoken_reply or "1 lead" in r1.spoken_reply

    await finished_log.refresh_from_db()
    assert finished_log.announced_at is not None

    # A second, unrelated turn must NOT repeat news already delivered.
    r2 = await agent.dispatch("what can you do", tenant, user)
    assert "fintech" not in r2.spoken_reply


@pytest.mark.asyncio
async def test_unrecognized_lists_only_real_capabilities(db):
    from models import Tenant, User

    tenant = await Tenant.create(name="Joke Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"joke-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.extract_intent = AsyncMock(
        return_value=VoiceIntentResponse(
            confidence=0.1,
            missing_fields=["industry", "location", "target_count"],
        )
    )
    # The router itself generates a transcript-aware reply — dynamic, not a
    # fixed template — dispatch() just relays it.
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability="unrecognized",
            confidence=0.1,
            suggested_reply=(
                "Sir, that's outside what I can do — I can find me leads or "
                "check your pipeline status, though."
            ),
        )
    )
    registry = CapabilityRegistryService()
    agent = build_compass_agent(
        voice_service=voice,
        capability_registry=registry,
        narrate=False,
    )

    response = await agent.dispatch("tell me a joke", tenant, user)
    assert response.status == CompassCommandStatus.UNRECOGNIZED.value
    assert "brew coffee" not in response.spoken_reply.lower()
    assert "find me leads" in response.spoken_reply.lower()

    log = await CompassCommandLog.get(id=response.command_id)
    assert log.status == CompassCommandStatus.UNRECOGNIZED
    history = [h["status"] for h in log.status_history]
    assert history[0] == "received"
    assert history[-1] == "unrecognized"


@pytest.mark.asyncio
async def test_unrecognized_falls_back_to_honest_message_when_router_gives_no_reply(db):
    """If the router's own LLM call failed entirely (no suggested_reply), the
    fallback must be honest about not understanding — never a fake capability
    list pretending to be a real contextual response."""
    from models import Tenant, User

    tenant = await Tenant.create(name="Fallback Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"fallback-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(capability="unrecognized", confidence=0.0)
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    response = await agent.dispatch("paksitani", tenant, user)
    assert response.status == CompassCommandStatus.UNRECOGNIZED.value
    assert response.spoken_reply == "Sir, I couldn't process that just now — could you try again?"


@pytest.mark.asyncio
async def test_full_pipeline_narration_order_via_sse(db):
    from helpers import subscribe
    from models import Tenant, User

    clear_tts_store()
    tenant = await Tenant.create(name="Narrate Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"narrate-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    voice = AsyncMock()
    voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    voice.extract_intent = AsyncMock(
        return_value=_intent(
            industry="SaaS",
            location="US",
            target_count=1,
            keywords=["ai"],
        )
    )
    voice.route_capability = AsyncMock(
        return_value=_decision(
            industry="SaaS",
            location="US",
            target_count=1,
            keywords=["ai"],
        )
    )
    # Dispatch without auto-follow so the test can subscribe first, then replay.
    agent = build_compass_agent(
        voice_service=voice,
        tts_service=_working_tts(),
        narrate=False,
    )

    original_invoke = agent._invoke_handler

    async def _invoke_with_empty(match, *, tenant, user, intent):
        intent = {**intent, "force_empty_candidates": True}
        return await original_invoke(match, tenant=tenant, user=user, intent=intent)

    agent._invoke_handler = _invoke_with_empty  # type: ignore[method-assign]

    response = await agent.dispatch("find me 1 SaaS companies in the US", tenant, user)
    assert response.status == CompassCommandStatus.IN_PROGRESS.value
    assert response.pipeline_run_id is not None
    run_id = int(response.pipeline_run_id)

    # Wait for deferred pipeline to finish, then attach SSE and replay narration.
    deadline = time.time() + 20
    run = await PipelineRun.get(id=run_id)
    while str(run.status) not in {"completed", "failed", "cancelled"} and time.time() < deadline:
        await asyncio.sleep(0.1)
        await run.refresh_from_db()

    narrations: list[dict[str, Any]] = []

    async def collect():
        async for frame in subscribe(run_id, poll_timeout=0.2):
            payload = json.loads(frame.removeprefix("data: ").strip())
            if payload.get("event") == "narration" or payload.get("type") == "narration":
                narrations.append(payload)
            if len(narrations) >= 6:
                break

    collector = asyncio.create_task(collect())
    await asyncio.sleep(0.3)
    await agent._follow_pipeline(response.command_id, run_id)
    await asyncio.wait_for(collector, timeout=10)

    texts = [n.get("text", "") for n in narrations]
    joined = " ".join(texts)
    assert "Scout" in joined
    assert "Atlas" in joined
    assert "Sage" in joined
    # Persona order preserved across narration sequence.
    scout_i = next(i for i, t in enumerate(texts) if "Scout" in t)
    atlas_i = next(i for i, t in enumerate(texts) if "Atlas" in t)
    sage_i = next(i for i, t in enumerate(texts) if "Sage" in t)
    assert scout_i < atlas_i < sage_i
    for item in narrations:
        assert item.get("persona") == "Compass"
        assert item.get("audio_available") is True
        assert item.get("audio_id")

    log = await CompassCommandLog.get(id=response.command_id)
    history = [h["status"] for h in log.status_history]
    assert history[0] == "received"
    assert "acknowledged" in history
    assert "dispatched" in history
    assert "in_progress" in history
    assert history[-1] == "completed"


@pytest.mark.asyncio
async def test_agent_failure_narration_is_graceful(db):
    from helpers import publish, subscribe

    run_id = 9024001
    frames: list[dict] = []

    async def collect():
        async for frame in subscribe(run_id, poll_timeout=0.2):
            payload = json.loads(frame.removeprefix("data: ").strip())
            frames.append(payload)
            if payload.get("status") == "completed":
                break

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.2)

    from services.agents.compass_agent import CompassAgent

    agent = build_compass_agent(narrate=True, tts_service=_working_tts())
    # Simulate mid-run failure + continuation to completion.
    await agent._publish_narration(
        run_id,
        narration_line({"agent": "enrichment", "status": "failed"}) or "",
        {"agent": "enrichment", "status": "failed"},
        command_log_id=1,
    )
    publish(
        run_id,
        {"agent": "pipeline", "status": "completed", "pipeline_run_id": run_id},
    )
    await asyncio.wait_for(task, timeout=5)

    narrations = [f for f in frames if f.get("event") == "narration"]
    assert narrations
    assert "issue" in narrations[0]["text"].lower()
    assert "continuing" in narrations[0]["text"].lower()
    assert narrations[0].get("audio_available") is True


@pytest.mark.asyncio
async def test_compass_http_route_ack(client, db, monkeypatch):
    from helpers import get_voice_service
    from main import app

    monkeypatch.setattr("tasks.run_pipeline.delay", lambda *_a, **_k: None)
    token = _signup(client, f"http-compass-{time.time_ns()}@example.com")
    mock_voice = AsyncMock()
    mock_voice.compose_clarifying_reply = AsyncMock(side_effect=_stub_clarify)
    mock_voice.extract_intent = AsyncMock(
        return_value=_intent(target_count=1, industry="SaaS", location="US")
    )
    mock_voice.route_capability = AsyncMock(
        return_value=_decision(target_count=1, industry="SaaS", location="US")
    )
    app.dependency_overrides[get_voice_service] = lambda: mock_voice
    try:
        started = time.perf_counter()
        response = client.post(
            "/voice/compass/command",
            headers=_auth(token),
            json={"transcript": "find me 1 SaaS companies in the US"},
        )
        elapsed = time.perf_counter() - started
        assert response.status_code == 200, response.text
        body = response.json()
        assert elapsed < 1.5
        assert body["status"] in {"in_progress", "completed"}
        assert body["pipeline_run_id"] is not None
        assert "on it" in body["spoken_reply"].lower()
    finally:
        app.dependency_overrides.pop(get_voice_service, None)


@pytest.mark.asyncio
async def test_command_log_status_history_ordering(db):
    repo = CompassCommandLogRepository()
    from models import Tenant, User

    tenant = await Tenant.create(name="Hist Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"hist-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    log = await repo.create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="x",
        status=CompassCommandStatus.RECEIVED,
        status_history=[{"status": "received", "at": "t0"}],
    )
    await repo.update_status(log.id, CompassCommandStatus.ACKNOWLEDGED)
    await repo.update_status(log.id, CompassCommandStatus.DISPATCHED)
    await repo.update_status(log.id, CompassCommandStatus.IN_PROGRESS)
    await repo.update_status(log.id, CompassCommandStatus.COMPLETED)
    refreshed = await repo.get_by_id(log.id)
    assert refreshed is not None
    assert [h["status"] for h in refreshed.status_history] == [
        "received",
        "acknowledged",
        "dispatched",
        "in_progress",
        "completed",
    ]


@pytest.mark.asyncio
async def test_dispatch_resolves_pipeline_by_name_not_just_most_recent(db):
    """A spoken reference like 'the fintech pipeline' must resolve to the
    matching pipeline by its industry label, not silently fall back to
    whichever pipeline happens to be most recent."""
    from models import Tenant, User

    tenant = await Tenant.create(name="Name Resolve Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"nameresolve-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    fintech_run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "fintech", "location": "US", "target_count": 5},
        status="discovery",
    )
    # More recent than the fintech one — proves name-matching is what's
    # picking the right pipeline, not the most-recent fallback.
    await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "robotics", "location": "JP", "target_count": 3},
        status="discovery",
    )

    voice = AsyncMock()
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability="cancel_pipeline",
            pipeline_name="fintech",
            confidence=0.9,
            suggested_reply="Sure, cancelling that now.",
        )
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    response = await agent.dispatch("cancel the fintech pipeline", tenant, user)

    assert response.pipeline_run_id == str(fintech_run.id)
    await fintech_run.refresh_from_db()
    assert str(fintech_run.status) == "cancelled"


@pytest.mark.asyncio
async def test_dispatch_resolves_lead_by_name(db):
    """A spoken lead reference like 'the Acme lead' must resolve to the
    matching lead by company name, not require a numeric lead_id."""
    from models import Lead, Tenant, User

    tenant = await Tenant.create(name="Lead Name Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"leadname-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "saas", "location": "US", "target_count": 5},
        status="completed",
    )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Acme Corp",
        website="https://acme.example",
        tech_stack=[],
        fit_score=88,
        flag=FlagColor.GREEN,
    )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Beta Inc",
        website="https://beta.example",
        tech_stack=[],
        fit_score=40,
        flag=FlagColor.YELLOW,
    )

    voice = AsyncMock()
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability="get_lead_detail",
            lead_name="Acme",
            confidence=0.9,
            suggested_reply="Sure, let me pull that up.",
        )
    )
    agent = build_compass_agent(voice_service=voice, narrate=False)

    response = await agent.dispatch("tell me about the Acme lead", tenant, user)

    assert "Acme Corp" in response.spoken_reply
    assert "88" in response.spoken_reply
    assert "Beta" not in response.spoken_reply
