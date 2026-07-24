"""Step 25 — ElevenLabs TTS + Compass text-only fallback + audio route."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from exceptions.custom_exception import ExternalServiceError
from services import build_compass_agent, build_tts_service
from services.tts_service import TtsService, clear_tts_store


# Minimal MPEG frame header — enough for "looks like audio" / file write checks.
_FAKE_MP3 = b"\xff\xfb\x90\x00" + b"\x00" * 64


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
        json={"name": "TTS Co", "email": email, "password": "password123"},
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


def _mock_http(status_code: int = 200, content: bytes = _FAKE_MP3) -> httpx.AsyncClient:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status_code, content=content)
    )
    return httpx.AsyncClient(transport=transport)


@pytest.mark.asyncio
async def test_synthesize_returns_audio_bytes_and_can_save_mp3(tmp_path: Path):
    clear_tts_store()
    tts = TtsService(
        api_key="test-key-not-real",
        default_voice_id="voice-abc",
        http_client=_mock_http(200, _FAKE_MP3),
    )
    audio = await tts.synthesize("Scout found 12 companies.")
    assert isinstance(audio, bytes)
    assert len(audio) > 0
    assert audio[:2] == b"\xff\xfb"

    out = tmp_path / "compass-sample.mp3"
    out.write_bytes(audio)
    assert out.stat().st_size == len(audio)


@pytest.mark.asyncio
async def test_bad_api_key_raises_external_service_error():
    tts = TtsService(
        api_key="bad-key",
        default_voice_id="voice-abc",
        http_client=_mock_http(401, b'{"detail":"invalid"}'),
    )
    with pytest.raises(ExternalServiceError) as exc:
        await tts.synthesize("hello")
    assert "401" in exc.value.message
    # Message must never echo the key material.
    assert "bad-key" not in exc.value.message


@pytest.mark.asyncio
async def test_missing_config_raises_external_service_error():
    tts = TtsService(api_key="", default_voice_id="voice")
    with pytest.raises(ExternalServiceError):
        await tts.synthesize("hello")


@pytest.mark.asyncio
async def test_compass_narration_falls_back_to_text_only_on_tts_failure(db):
    from helpers import subscribe
    from models import Tenant, User
    import asyncio
    import json

    clear_tts_store()
    tenant = await Tenant.create(name="TTS Fail Co", api_key=f"k-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"tts-fail-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    failing = TtsService(
        api_key="bad",
        default_voice_id="voice",
        http_client=_mock_http(401, b"nope"),
    )
    agent = build_compass_agent(tts_service=failing, narrate=True)

    run_id = 925001
    frames: list[dict] = []

    async def collect():
        async for frame in subscribe(run_id, poll_timeout=0.2):
            frames.append(json.loads(frame.removeprefix("data: ").strip()))
            if frames and frames[-1].get("event") == "narration":
                break

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.25)
    # Should not raise — SSE narration still published as text-only.
    await agent._publish_narration(
        run_id,
        "Atlas ran into an issue and I've logged it — the rest of the pipeline is continuing with what we have so far.",
        {"agent": "enrichment", "status": "failed"},
        command_log_id=42,
    )
    await asyncio.wait_for(task, timeout=5)

    assert frames
    event = frames[-1]
    assert event["event"] == "narration"
    assert event["text"]
    assert event.get("audio_available") is False
    assert event.get("tts_error") == "unavailable"
    assert "audio_id" not in event


@pytest.mark.asyncio
async def test_audio_route_returns_mp3_and_404(client, db):
    clear_tts_store()
    token = _signup(client, f"tts-route-{time.time_ns()}@example.com")
    headers = _auth(token)

    # Create a real command log via Compass unrecognized path (no pipeline).
    from helpers import get_voice_service
    from main import app
    from schemas.voice import VoiceIntentResponse

    from schemas.voice import CompassIntentDecision

    mock_voice = AsyncMock()
    mock_voice.extract_intent = AsyncMock(
        return_value=VoiceIntentResponse(confidence=0.1)
    )
    mock_voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(capability="unrecognized", confidence=0.1)
    )
    app.dependency_overrides[get_voice_service] = lambda: mock_voice
    try:
        created = client.post(
            "/voice/compass/command",
            headers=headers,
            json={"transcript": "tell me a joke"},
        )
        assert created.status_code == 200, created.text
        command_id = created.json()["command_id"]
        assert command_id is not None
    finally:
        app.dependency_overrides.pop(get_voice_service, None)

    # Seed audio for that command as if narration stored it.
    tts = build_tts_service(
        api_key="k",
        default_voice_id="v",
        http_client=_mock_http(200, _FAKE_MP3),
    )
    tts.store_audio(command_id, _FAKE_MP3, text="Sir, on it.")

    # Wire get_tts_service so route uses store with seeded bytes in Redis/local.
    from helpers import get_tts_service

    app.dependency_overrides[get_tts_service] = lambda: tts
    try:
        ok = client.get(f"/voice/compass/audio/{command_id}", headers=headers)
        assert ok.status_code == 200, ok.text
        assert ok.headers["content-type"].startswith("audio/mpeg")
        assert ok.content == _FAKE_MP3

        missing = client.get("/voice/compass/audio/999999", headers=headers)
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.pop(get_tts_service, None)


@pytest.mark.asyncio
async def test_api_key_never_appears_in_logs(caplog):
    clear_tts_store()
    secret = "sk_super_secret_elevenlabs_key_xyz"
    tts = TtsService(
        api_key=secret,
        default_voice_id="voice-abc",
        http_client=_mock_http(500, b"err"),
    )
    with caplog.at_level(logging.DEBUG, logger="leadforge.tts"):
        with pytest.raises(ExternalServiceError):
            await tts.synthesize("do not leak me")
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in joined
    assert "xi-api-key" not in joined.lower()


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (
        __import__("os").environ.get("ELEVENLABS_API_KEY")
        and __import__("os").environ.get("ELEVENLABS_VOICE_ID")
        and __import__("os").environ.get("ELEVENLABS_API_KEY")
        not in {"", "replace-me"}
    ),
    reason="Set ELEVENLABS_API_KEY + ELEVENLABS_VOICE_ID in env for live smoke",
)
async def test_live_elevenlabs_synthesize_saves_mp3():
    """Optional live checkpoint — skip unless real credentials are configured."""
    from config.settings import get_settings

    get_settings.cache_clear()
    tts = build_tts_service()
    audio = await tts.synthesize(
        "Sir, on it — Scout is finding matching companies."
    )
    assert len(audio) > 500
    out = Path("compass-live-sample.mp3")
    out.write_bytes(audio)
    assert out.exists()
