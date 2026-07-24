"""
Step 27 — Full voice + multi-agent Compass integration.

Run against docker-compose.test.yml (isolated Postgres/Redis):

  docker compose -f docker-compose.test.yml up -d --wait
  $env:LEADFORGE_TEST_COMPOSE=1
  pytest tests/test_compass_integration.py -v

External Search / OpenAI / ElevenLabs are stubbed for CI. For a live demo
smoke (real OpenAI + Serper + ElevenLabs audio), run the same HTTP flow against the
dev stack without these stubs and listen to GET /voice/compass/audio/{id}.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager, contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from config.constants import AGENT_PERSONAS
from exceptions.custom_exception import ExternalServiceError
from models import AgentStepLog, CompassCommandLog, Lead, PipelineRun
from repositories import (
    CompassCommandLogRepository,
    LeadRepository,
    PipelineRunRepository,
)
from schemas.voice import CompassIntentDecision, VoiceIntentResponse
from services import (
    CrmService,
    ExportService,
    LeadService,
    TenantService,
    build_capability_registry_service,
    build_compass_agent,
    build_pipeline_service,
)
from services.capability_registry_service import CapabilityRegistryService
from services.search_service import SearchResult, SearchService
from services.tts_service import TtsService, clear_tts_store

POLL_TIMEOUT_SECONDS = 120
TRANSCRIPT_HAPPY = "find me 15 Shopify skincare brands in the US"
PERSONA_ORDER = ("Scout", "Atlas", "Sage", "Muse", "Echo")
_FAKE_MP3 = b"\xff\xfb\x90\x00" + b"\x00" * 64


@pytest.fixture
def app_for_async(db):
    from main import app

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    yield app
    app.router.lifespan_context = original
    app.dependency_overrides.clear()
    clear_tts_store()


class _CountingTts(TtsService):
    """Records every synthesize call; never hits ElevenLabs."""

    def __init__(self, *, fail: bool = False) -> None:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=_FAKE_MP3)
        )
        super().__init__(
            api_key="test-key",
            default_voice_id="test-voice",
            http_client=httpx.AsyncClient(transport=transport),
        )
        self.fail = fail
        self.calls: list[str] = []

    async def synthesize(
        self, text: str, voice_id: str | None = None
    ) -> bytes:
        self.calls.append(text)
        if self.fail:
            raise ExternalServiceError("ElevenLabs TTS failed with status 401")
        return await super().synthesize(text, voice_id=voice_id)


class _ShopifySkincareSearch:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        q = query.lower()
        if "ceo" in q or "founder" in q:
            return [
                SearchResult(
                    title="Jordan Lee - Founder",
                    link="https://linkedin.com/in/jordanlee",
                    snippet="Founder",
                )
            ]
        if "funding" in q or "raised" in q or "news" in q:
            return [
                SearchResult(
                    title="Raises seed round",
                    link="https://news.example/skin",
                    snippet="Raised $2M for clean beauty",
                )
            ]
        brands = [
            ("Glow Ritual", "https://glowritual.myshopify.com"),
            ("Dew Lab", "https://dewlab.myshopify.com"),
            ("Clay & Co", "https://clayandco.myshopify.com"),
            ("Satin Botanics", "https://satinbotanics.myshopify.com"),
            ("Lumina Skin", "https://luminaskin.myshopify.com"),
            ("Harbor Beauty", "https://harborbeauty.myshopify.com"),
            ("Orchid Daily", "https://orchiddaily.myshopify.com"),
            ("Pine & Petal", "https://pineandpetal.myshopify.com"),
        ]
        return [
            SearchResult(title=name, link=url, snippet="Shopify skincare brand")
            for name, url in brands
        ][:num]


def _agent_llm():
    async def _invoke(system: str, user: str) -> str:
        system_l = system.lower()
        if "touch_1" in system_l or "sequences" in system_l:
            company = "Glow Ritual"
            for name in (
                "Glow Ritual",
                "Dew Lab",
                "Clay & Co",
                "Satin Botanics",
                "Lumina Skin",
            ):
                if name.lower() in user.lower():
                    company = name
                    break
            return json.dumps(
                {
                    "touch_1": {
                        "day": 1,
                        "channel": "email",
                        "subject": f"{company}: clean beauty ops",
                        "body": (
                            f"Saw {company}'s Shopify stack — curious about "
                            "fulfillment bottlenecks."
                        ),
                    },
                    "touch_2": {
                        "day": 3,
                        "channel": "email",
                        "subject": f"Re: {company}: clean beauty ops",
                        "body": (
                            f"Different angle on {company}: inventory vs creative — "
                            "which is the louder constraint this quarter?"
                        ),
                    },
                    "touch_3": {
                        "day": 7,
                        "channel": "email",
                        "subject": f"Last note — {company}",
                        "body": f"Closing the loop on {company}. Happy to reconnect later.",
                    },
                }
            )
        if "opener" in system_l:
            return "Loved your latest Shopify drop — how is retention holding?"
        return json.dumps(
            {
                "industry_score": 90,
                "size_score": 85,
                "signal_score": 88,
                "decision_maker_score": 82,
                "reasoning": "Strong Shopify skincare ICP match",
            }
        )

    return _invoke


@contextmanager
def stub_external_agents():
    llm = _agent_llm()
    search = SearchService(_ShopifySkincareSearch())

    async def _fake_homepage(url: str) -> tuple[int | None, str, str | None]:
        html = '<html><script src="cdn.shopify.com/s/files"></script></html>'
        return 200, html, None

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
        patch(
            "services.agents.enrichment_agent.default_fetch_homepage",
            _fake_homepage,
        ),
    ):
        yield


def _happy_intent() -> VoiceIntentResponse:
    return VoiceIntentResponse(
        industry="skincare",
        company_size="11-50",
        location="US",
        keywords=["Shopify", "skincare"],
        target_count=15,
        confidence=0.92,
        missing_fields=[],
    )


def _decision_from_intent(
    intent: VoiceIntentResponse,
    *,
    capability: str = "run_pipeline",
    suggested_reply: str | None = "Sir, on it — starting that now.",
) -> CompassIntentDecision:
    """Translates the old ICP-only test fixture shape into a router decision."""
    return CompassIntentDecision(
        capability=capability,
        industry=intent.industry,
        company_size=intent.company_size,
        location=intent.location,
        keywords=intent.keywords,
        target_count=intent.target_count,
        confidence=intent.confidence,
        suggested_reply=suggested_reply,
    )


def _wire_voice(
    app,
    intent: VoiceIntentResponse,
    *,
    capability: str = "run_pipeline",
    suggested_reply: str | None = "Sir, on it — starting that now.",
) -> None:
    from helpers import get_voice_service
    from services.voice_service import VoiceService

    # Keep real list_commands / get_command_audio / get_progress; only stub
    # ICP extraction and capability routing (both would otherwise hit the
    # real OpenAI API in tests).
    service = VoiceService()
    service.extract_intent = AsyncMock(return_value=intent)  # type: ignore[method-assign]
    service.route_capability = AsyncMock(  # type: ignore[method-assign]
        return_value=_decision_from_intent(
            intent, capability=capability, suggested_reply=suggested_reply
        )
    )
    service.compose_clarifying_reply = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda **kw: (
            "Sir, I just need the " + ", ".join(kw["missing_fields"]) + " to run that."
        )
    )
    app.dependency_overrides[get_voice_service] = lambda: service


def _wire_tts(app, tts: _CountingTts) -> None:
    from helpers import get_tts_service

    app.dependency_overrides[get_tts_service] = lambda: tts


def _build_agent(voice, tts: _CountingTts):
    return build_compass_agent(
        voice_service=voice,
        capability_registry=build_capability_registry_service(),
        pipeline_service=build_pipeline_service(),
        lead_service=LeadService(
            lead_repo=LeadRepository(),
            pipeline_repo=PipelineRunRepository(),
        ),
        export_service=ExportService(
            lead_repo=LeadRepository(),
            pipeline_repo=PipelineRunRepository(),
        ),
        crm_service=CrmService(
            lead_repo=LeadRepository(),
            pipeline_repo=PipelineRunRepository(),
        ),
        tenant_service=TenantService(),
        tts_service=tts,
        command_log_repo=CompassCommandLogRepository(),
        narrate=False,
    )


async def _signup(ac: AsyncClient, *, email: str, name: str) -> str:
    from tests.conftest import latest_otp_code

    response = await ac.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": "password123"},
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    verify = await ac.post(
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


async def _poll_pipeline_completed(
    ac: AsyncClient, token: str, pipeline_id: int
) -> dict[str, Any]:
    deadline = time.time() + POLL_TIMEOUT_SECONDS
    last: dict[str, Any] = {}
    while time.time() < deadline:
        response = await ac.get(
            f"/pipelines/{pipeline_id}", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("status") in {"completed", "failed", "cancelled"}:
            return last
        await asyncio.sleep(0.25)
    pytest.fail(f"Pipeline {pipeline_id} did not finish; last={last}")


async def _collect_narrations(
    pipeline_id: int, min_frames: int = 5, timeout: float = 20.0
) -> list[dict]:
    from helpers import subscribe

    frames: list[dict] = []
    deadline = time.time() + timeout

    async def _run():
        async for chunk in subscribe(pipeline_id, poll_timeout=0.2):
            payload = json.loads(chunk.removeprefix("data: ").strip())
            if payload.get("event") == "narration" or payload.get("type") == "narration":
                frames.append(payload)
            if len(frames) >= min_frames:
                break
            if time.time() > deadline:
                break

    try:
        await asyncio.wait_for(_run(), timeout=timeout)
    except TimeoutError:
        pass
    return frames


def _assert_persona_order(narrations: list[dict[str, Any]]) -> None:
    texts = [n.get("text") or "" for n in narrations]
    joined = " ".join(texts)
    for persona in PERSONA_ORDER:
        assert persona in joined, (
            f"missing persona {persona} in narration; texts={texts}"
        )
        key = {
            "Scout": "discovery",
            "Atlas": "enrichment",
            "Sage": "qualification",
            "Muse": "personalization",
            "Echo": "outreach",
        }[persona]
        assert AGENT_PERSONAS[key] == persona

    first_idx = {
        persona: next(i for i, t in enumerate(texts) if persona in t)
        for persona in PERSONA_ORDER
    }
    assert (
        first_idx["Scout"]
        < first_idx["Atlas"]
        < first_idx["Sage"]
        < first_idx["Muse"]
        < first_idx["Echo"]
    ), first_idx


@pytest.mark.integration
@pytest.mark.asyncio
async def test_full_compass_voice_multi_agent_flow(app_for_async):
    app = app_for_async
    tts = _CountingTts(fail=False)
    _wire_voice(app, _happy_intent())
    _wire_tts(app, tts)

    from helpers import get_voice_service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        token = await _signup(
            ac,
            email=f"compass-a-{time.time_ns()}@example.com",
            name="Compass Tenant A",
        )

        with stub_external_agents():
            started = time.perf_counter()
            response = await ac.post(
                "/voice/compass/command",
                headers=_auth(token),
                json={"transcript": TRANSCRIPT_HAPPY},
            )
            elapsed = time.perf_counter() - started

            assert response.status_code == 200, response.text
            body = response.json()
            assert elapsed < 1.0, f"ack too slow: {elapsed:.3f}s"
            assert "on it" in body["spoken_reply"].lower()
            assert body["status"] == "in_progress"
            assert body["pipeline_run_id"] is not None
            assert body["command_id"] is not None

            pipeline_id = int(body["pipeline_run_id"])
            command_id = int(body["command_id"])

            # ASGI transport can drop fire-and-forget create_task; kick if needed.
            await asyncio.sleep(0.15)
            run = await PipelineRun.get(id=pipeline_id)
            if str(run.status) == "pending":
                from tasks import run_pipeline

                run_pipeline.delay(str(pipeline_id))

            detail = await _poll_pipeline_completed(ac, token, pipeline_id)
            assert detail["status"] == "completed", detail

            # Deterministic narration capture: subscribe then replay follow.
            tts.calls.clear()
            voice = app.dependency_overrides[get_voice_service]()
            agent = _build_agent(voice, tts)
            collector = asyncio.create_task(
                _collect_narrations(pipeline_id, min_frames=12)
            )
            await asyncio.sleep(0.35)
            await agent._follow_pipeline(command_id, pipeline_id)
            narrations = await collector

    _assert_persona_order(narrations)
    assert len(tts.calls) >= 5, tts.calls
    assert all(n.get("audio_available") is True for n in narrations)
    assert all(n.get("audio_id") for n in narrations)
    assert all(n.get("persona") == AGENT_PERSONAS["orchestrator"] for n in narrations)

    log = await CompassCommandLog.get(id=command_id)
    history = [h["status"] for h in (log.status_history or [])]
    assert history[0] == "received"
    assert "acknowledged" in history
    assert "dispatched" in history
    assert "in_progress" in history
    assert history[-1] == "completed"
    assert log.matched_capability == "run_pipeline"

    leads = await Lead.filter(pipeline_run_id=pipeline_id)
    assert leads, "expected leads from Shopify skincare search"
    steps = await AgentStepLog.filter(pipeline_run_id=pipeline_id)
    assert {s.agent_name for s in steps} == {
        "discovery",
        "enrichment",
        "relay",
        "qualification",
        "personalization",
        "outreach",
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_tts_failure_falls_back_to_text_only_narration(app_for_async):
    app = app_for_async
    tts = _CountingTts(fail=True)
    _wire_voice(app, _happy_intent())
    _wire_tts(app, tts)

    from helpers import get_voice_service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        token = await _signup(
            ac,
            email=f"compass-tts-{time.time_ns()}@example.com",
            name="Compass TTS Fail",
        )
        with stub_external_agents():
            response = await ac.post(
                "/voice/compass/command",
                headers=_auth(token),
                json={"transcript": TRANSCRIPT_HAPPY},
            )
            assert response.status_code == 200, response.text
            pipeline_id = int(response.json()["pipeline_run_id"])
            command_id = int(response.json()["command_id"])
            await asyncio.sleep(0.15)
            run = await PipelineRun.get(id=pipeline_id)
            if str(run.status) == "pending":
                from tasks import run_pipeline

                run_pipeline.delay(str(pipeline_id))
            detail = await _poll_pipeline_completed(ac, token, pipeline_id)
            assert detail["status"] == "completed"

            tts.calls.clear()
            voice = app.dependency_overrides[get_voice_service]()
            agent = _build_agent(voice, tts)
            collector = asyncio.create_task(
                _collect_narrations(pipeline_id, min_frames=5)
            )
            await asyncio.sleep(0.35)
            await agent._follow_pipeline(command_id, pipeline_id)
            narrations = await collector

    assert narrations, "expected text-only narration frames"
    assert all(n.get("audio_available") is False for n in narrations)
    assert all(n.get("tts_error") == "unavailable" for n in narrations)
    assert all(n.get("text") for n in narrations)
    assert len(tts.calls) >= 5


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unrecognized_command_no_pipeline_side_effects(app_for_async):
    app = app_for_async
    _wire_voice(
        app,
        VoiceIntentResponse(
            confidence=0.1,
            missing_fields=["industry", "location", "target_count"],
        ),
        capability="unrecognized",
    )
    _wire_tts(app, _CountingTts())

    before_runs = await PipelineRun.all().count()
    before_steps = await AgentStepLog.all().count()
    before_leads = await Lead.all().count()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        token = await _signup(
            ac,
            email=f"compass-unk-{time.time_ns()}@example.com",
            name="Compass Unk",
        )
        response = await ac.post(
            "/voice/compass/command",
            headers=_auth(token),
            json={"transcript": "what's the capital of France"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "unrecognized"
        assert body["pipeline_run_id"] is None
        assert body["spoken_reply"]

        listed = await ac.get("/voice/commands", headers=_auth(token))
        assert listed.status_code == 200
        cmds = listed.json()["commands"]
        assert any(c["status"] == "unrecognized" for c in cmds)

    assert await PipelineRun.all().count() == before_runs
    assert await AgentStepLog.all().count() == before_steps
    assert await Lead.all().count() == before_leads


@pytest.mark.integration
@pytest.mark.asyncio
async def test_incomplete_command_clarifies_without_dispatch(app_for_async):
    app = app_for_async
    _wire_voice(
        app,
        VoiceIntentResponse(
            industry="skincare",
            company_size="11-50",
            location="US",
            keywords=["Shopify"],
            target_count=None,
            confidence=0.55,
            missing_fields=["target_count"],
        ),
        suggested_reply="Sir, I just need the target_count to run that.",
    )
    _wire_tts(app, _CountingTts())

    before_runs = await PipelineRun.all().count()
    before_steps = await AgentStepLog.all().count()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        token = await _signup(
            ac,
            email=f"compass-inc-{time.time_ns()}@example.com",
            name="Compass Incomplete",
        )
        response = await ac.post(
            "/voice/compass/command",
            headers=_auth(token),
            json={"transcript": "find me Shopify skincare brands in the US"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "awaiting_clarification"
        assert body["pipeline_run_id"] is None
        assert "target_count" in body["spoken_reply"]

        log = await CompassCommandLog.get(id=body["command_id"])
        assert log.matched_capability == "run_pipeline"
        assert log.pipeline_run_id is None
        assert str(log.status) == "awaiting_clarification"

    assert await PipelineRun.all().count() == before_runs
    assert await AgentStepLog.all().count() == before_steps


@pytest.mark.integration
@pytest.mark.asyncio
async def test_second_tenant_full_isolation(app_for_async):
    app = app_for_async
    tts = _CountingTts()
    _wire_voice(app, _happy_intent())
    _wire_tts(app, tts)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        token_a = await _signup(
            ac,
            email=f"compass-iso-a-{time.time_ns()}@example.com",
            name="Compass Iso A",
        )
        token_b = await _signup(
            ac,
            email=f"compass-iso-b-{time.time_ns()}@example.com",
            name="Compass Iso B",
        )

        with stub_external_agents():
            a_resp = await ac.post(
                "/voice/compass/command",
                headers=_auth(token_a),
                json={"transcript": TRANSCRIPT_HAPPY},
            )
            b_resp = await ac.post(
                "/voice/compass/command",
                headers=_auth(token_b),
                json={"transcript": TRANSCRIPT_HAPPY},
            )
            assert a_resp.status_code == 200 and b_resp.status_code == 200
            a_pipe = int(a_resp.json()["pipeline_run_id"])
            b_pipe = int(b_resp.json()["pipeline_run_id"])
            assert a_pipe != b_pipe

            from tasks import run_pipeline

            await asyncio.sleep(0.15)
            for pid in (a_pipe, b_pipe):
                run = await PipelineRun.get(id=pid)
                if str(run.status) == "pending":
                    run_pipeline.delay(str(pid))

            await _poll_pipeline_completed(ac, token_a, a_pipe)
            await _poll_pipeline_completed(ac, token_b, b_pipe)

        list_a = (await ac.get("/voice/commands", headers=_auth(token_a))).json()
        list_b = (await ac.get("/voice/commands", headers=_auth(token_b))).json()
        ids_a = {c["id"] for c in list_a["commands"]}
        ids_b = {c["id"] for c in list_b["commands"]}
        assert ids_a.isdisjoint(ids_b)

        cross = await ac.get(f"/pipelines/{a_pipe}", headers=_auth(token_b))
        assert cross.status_code == 404

        a_run = await PipelineRun.get(id=a_pipe)
        b_run = await PipelineRun.get(id=b_pipe)
        assert a_run.tenant_id != b_run.tenant_id


@pytest.mark.integration
def test_capability_registry_match_required_clear_failure():
    """
    Guardrail: breaking CapabilityRegistryService.match must fail loudly.

    If match() is gutted to always return None, this fails with a specific
    message instead of a silent false pass later in the suite.
    """
    registry = CapabilityRegistryService()
    match = registry.match(
        {
            "transcript": TRANSCRIPT_HAPPY,
            "industry": "skincare",
            "location": "US",
            "target_count": 15,
            "keywords": ["Shopify", "skincare"],
        }
    )
    assert match is not None, (
        "CapabilityRegistryService.match returned None for a clear run_pipeline "
        "command — registry matching is broken"
    )
    assert match.key == "run_pipeline", match
    assert match.missing_fields == []


@pytest.mark.integration
def test_deliberate_match_breakage_is_detectable(monkeypatch):
    """Documented failure mode: match→None makes happy-path commands unrecognized."""
    monkeypatch.setattr(
        CapabilityRegistryService,
        "match",
        lambda self, intent: None,
    )
    registry = CapabilityRegistryService()
    assert (
        registry.match(
            {
                "transcript": TRANSCRIPT_HAPPY,
                "industry": "skincare",
                "location": "US",
                "target_count": 15,
            }
        )
        is None
    )
