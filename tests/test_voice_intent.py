import ast
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config.constants import VOICE_CONFIDENCE_THRESHOLD
from models import PipelineRun
from services.voice_service import VoiceService, parse_intent_payload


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
        json={"name": "Voice Co", "email": email, "password": "password123"},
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


COMPLETE_TRANSCRIPT = (
    "Find me 25 B2B SaaS companies in the United States, "
    "company size 11 to 50 employees, focused on AI and automation."
)

INCOMPLETE_TRANSCRIPT = (
    "Looking for SaaS companies that do AI, maybe around 25 leads."
)

UNRELATED_TRANSCRIPT = "what's the weather"


@pytest.mark.asyncio
async def test_complete_transcript_extracts_all_fields_high_confidence():
    async def llm(_system: str, user: str) -> str:
        assert "25 B2B SaaS" in user or "United States" in user
        return json.dumps(
            {
                "industry": "B2B SaaS",
                "company_size": "11-50",
                "location": "United States",
                "keywords": ["AI", "automation"],
                "target_count": 25,
                "confidence": 0.92,
                "missing_fields": [],
                "clarifying_question": None,
            }
        )

    result = await VoiceService(llm_invoke=llm).extract_intent(COMPLETE_TRANSCRIPT)
    assert result.industry == "B2B SaaS"
    assert result.company_size == "11-50"
    assert result.location == "United States"
    assert "AI" in result.keywords
    assert result.target_count == 25
    assert result.confidence >= VOICE_CONFIDENCE_THRESHOLD
    assert result.missing_fields == []
    assert result.clarifying_question is None


@pytest.mark.asyncio
async def test_incomplete_transcript_flags_missing_with_clarifying_question():
    async def llm(_system: str, _user: str) -> str:
        return json.dumps(
            {
                "industry": "SaaS",
                "company_size": None,
                "location": None,
                "keywords": ["AI"],
                "target_count": 25,
                "confidence": 0.55,
                "missing_fields": ["company_size", "location"],
                "clarifying_question": (
                    "What company size and location should I target?"
                ),
            }
        )

    result = await VoiceService(llm_invoke=llm).extract_intent(INCOMPLETE_TRANSCRIPT)
    assert "company_size" in result.missing_fields
    assert "location" in result.missing_fields
    assert result.clarifying_question
    assert "size" in result.clarifying_question.lower() or "location" in (
        result.clarifying_question.lower()
    )


@pytest.mark.asyncio
async def test_unrelated_transcript_low_confidence_no_pipeline_side_effect(db, client):
    runs_before = await PipelineRun.all().count()

    async def llm(_system: str, user: str) -> str:
        assert "weather" in user.lower()
        return json.dumps(
            {
                "industry": None,
                "company_size": None,
                "location": None,
                "keywords": [],
                "target_count": None,
                "confidence": 0.1,
                "missing_fields": [
                    "industry",
                    "company_size",
                    "location",
                    "keywords",
                    "target_count",
                ],
                "clarifying_question": (
                    "That doesn't sound like a lead search — "
                    "what industry and location should we target?"
                ),
            }
        )

    from helpers import get_voice_service
    from main import app
    from services.voice_service import VoiceService as VS

    app.dependency_overrides[get_voice_service] = lambda: VS(llm_invoke=llm)
    try:
        token = _signup(client, "voice-weather@example.com")
        response = client.post(
            "/voice/intent",
            headers=_auth(token),
            json={"transcript": UNRELATED_TRANSCRIPT},
        )
    finally:
        app.dependency_overrides.pop(get_voice_service, None)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["confidence"] < VOICE_CONFIDENCE_THRESHOLD
    assert body["missing_fields"]
    assert body["clarifying_question"]
    assert body["industry"] is None
    assert body["target_count"] is None

    runs_after = await PipelineRun.all().count()
    assert runs_after == runs_before


def test_voice_routes_never_imports_pipeline_service():
    path = Path(__file__).resolve().parents[1] / "routes" / "voice.routes.py"
    source = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            imported.add(module)
            for alias in node.names:
                imported.add(f"{module}.{alias.name}")

    blame = [
        name
        for name in imported
        if "pipeline.service" in name
        or name.endswith("pipeline_service")
        or name == "services.pipeline_service"
        or name.endswith("PipelineService")
    ]
    assert not blame, f"voice.routes.py must not import pipeline service: {blame}"
    assert "pipeline.service" not in source
    assert "PipelineService" not in source
    assert "pipeline_service" not in source


@pytest.mark.asyncio
async def test_parse_intent_policy_forces_clarifying_when_missing():
    parsed = parse_intent_payload(
        json.dumps(
            {
                "industry": "SaaS",
                "company_size": "11-50",
                "location": "US",
                "keywords": ["b2b"],
                "target_count": 10,
                "confidence": 0.9,
                "missing_fields": [],
                "clarifying_question": "ignored when complete",
            }
        )
    )
    assert parsed.clarifying_question is None

    incomplete = parse_intent_payload(
        json.dumps(
            {
                "industry": "SaaS",
                "company_size": None,
                "location": None,
                "keywords": [],
                "target_count": None,
                "confidence": 0.7,
                "missing_fields": [],
                "clarifying_question": None,
            }
        )
    )
    assert incomplete.missing_fields
    assert incomplete.clarifying_question
