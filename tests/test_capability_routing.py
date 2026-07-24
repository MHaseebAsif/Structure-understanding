"""LLM-driven capability routing (replaces keyword-overlap scoring) + the
global Compass progress endpoint's aggregation logic."""

from __future__ import annotations

import json

from config.constants import AgentStepStatus, FlagColor, OutreachStatus
from models import AgentStepLog, Lead, PipelineRun, Tenant, User
from repositories import AgentStepLogRepository, LeadRepository, PipelineRunRepository
from services.voice_service import (
    CAPABILITY_CONFIDENCE_THRESHOLD,
    VoiceService,
    parse_capability_decision,
)


def test_parse_capability_decision_valid_json():
    raw = json.dumps(
        {
            "capability": "run_pipeline",
            "industry": "sports bikes",
            "location": "Pakistan",
            "target_count": 10,
            "confidence": 0.92,
        }
    )
    decision = parse_capability_decision(raw)
    assert decision.capability == "run_pipeline"
    assert decision.industry == "sports bikes"
    assert decision.location == "Pakistan"
    assert decision.target_count == 10
    assert decision.confidence == 0.92


def test_parse_capability_decision_rejects_hallucinated_capability():
    raw = json.dumps({"capability": "delete_the_database", "confidence": 0.99})
    decision = parse_capability_decision(raw)
    assert decision.capability == "unrecognized"


def test_parse_capability_decision_low_confidence_forced_unrecognized():
    raw = json.dumps({"capability": "run_pipeline", "confidence": 0.1})
    decision = parse_capability_decision(raw)
    assert decision.capability == "unrecognized"
    assert CAPABILITY_CONFIDENCE_THRESHOLD > 0.1


def test_parse_capability_decision_malformed_json_falls_back():
    decision = parse_capability_decision("not json at all")
    assert decision.capability == "unrecognized"
    assert decision.confidence == 0.0
    assert decision.suggested_reply is None


def test_parse_capability_decision_extracts_dynamic_suggested_reply():
    raw = json.dumps(
        {
            "capability": "unrecognized",
            "confidence": 0.2,
            "suggested_reply": "Sir, that's outside what I can do — try asking about your leads.",
        }
    )
    decision = parse_capability_decision(raw)
    assert decision.capability == "unrecognized"
    assert decision.suggested_reply == (
        "Sir, that's outside what I can do — try asking about your leads."
    )


def test_parse_capability_decision_extracts_pipeline_and_lead_ids():
    raw = json.dumps(
        {"capability": "check_pipeline_status", "pipeline_id": 25, "confidence": 0.8}
    )
    decision = parse_capability_decision(raw)
    assert decision.pipeline_id == 25

    raw2 = json.dumps(
        {"capability": "get_lead_detail", "lead_id": 3, "confidence": 0.8}
    )
    decision2 = parse_capability_decision(raw2)
    assert decision2.lead_id == 3


async def test_route_capability_understands_natural_phrasing_not_just_keywords(db):
    """
    The exact real-world failure that motivated this change: keyword-overlap
    scoring rejected "make a new pipeline of sports bikes" because it didn't
    lexically match the stored trigger "run a new pipeline" closely enough.
    A real understanding model should have no trouble with this phrasing.
    """

    async def fake_invoke(system: str, user: str) -> str:
        assert "sports bikes" in user
        return json.dumps(
            {
                "capability": "run_pipeline",
                "industry": "sports bikes",
                "location": None,
                "target_count": None,
                "confidence": 0.9,
            }
        )

    service = VoiceService(capability_router_invoke=fake_invoke)
    decision = await service.route_capability("make a new pipeline of sports bikes")
    assert decision.capability == "run_pipeline"
    assert decision.industry == "sports bikes"


async def test_route_capability_empty_transcript_is_unrecognized(db):
    service = VoiceService()
    decision = await service.route_capability("   ")
    assert decision.capability == "unrecognized"
    assert decision.confidence == 0.0


async def test_route_capability_llm_failure_soft_fails(db):
    async def broken_invoke(system: str, user: str) -> str:
        raise RuntimeError("simulated API outage")

    service = VoiceService(capability_router_invoke=broken_invoke)
    decision = await service.route_capability("find me leads")
    assert decision.capability == "unrecognized"


async def _seed_pipeline_with_progress(tenant: Tenant, user: User) -> PipelineRun:
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS", "location": "US", "target_count": 5},
        status="completed",
    )
    steps = [
        ("discovery", AgentStepStatus.DONE),
        ("enrichment", AgentStepStatus.DONE),
        ("relay", AgentStepStatus.DONE),
        ("qualification", AgentStepStatus.DONE),
        ("personalization", AgentStepStatus.DONE),
        ("outreach", AgentStepStatus.RUNNING),
    ]
    for agent_name, status in steps:
        await AgentStepLog.create(
            pipeline_run_id=run.id, agent_name=agent_name, status=status
        )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Acme Co",
        website="https://acme.example",
        tech_stack=[],
        flag=FlagColor.GREEN,
        contact_email="ceo@acme.example",
        sequence={"touch_1": {"subject": "Hi", "body": "Hello"}},
        outreach_status=OutreachStatus.SENT,
    )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Beta Co",
        website="https://beta.example",
        tech_stack=[],
        flag=FlagColor.YELLOW,
        contact_email=None,
        outreach_status=OutreachStatus.SKIPPED_NO_EMAIL,
    )
    await Lead.create(
        pipeline_run_id=run.id,
        company_name="Gamma Co",
        website="https://gamma.example",
        tech_stack=[],
        flag=FlagColor.RED,
    )
    return run


async def test_get_progress_returns_real_per_agent_and_lead_data(db):
    tenant = await Tenant.create(name="Progress Co", api_key="progress-key-1")
    user = await User.create(
        tenant_id=tenant.id, email="progress1@example.com", hashed_password="hash"
    )
    run = await _seed_pipeline_with_progress(tenant, user)

    service = VoiceService(
        pipeline_repo=PipelineRunRepository(),
        step_log_repo=AgentStepLogRepository(),
        lead_repo=LeadRepository(),
    )
    progress = await service.get_progress(tenant.id)

    assert len(progress.pipelines) == 1
    item = progress.pipelines[0]
    assert item.id == run.id
    assert item.leads_total == 3
    assert item.leads_green == 1
    assert item.leads_yellow == 1
    assert item.leads_red == 1
    assert item.outreach_sent == 1
    assert item.outreach_skipped_no_email == 1

    by_agent = {s.agent_name: s for s in item.agent_steps}
    assert by_agent["relay"].persona == "Relay"
    assert by_agent["relay"].status == "done"
    assert by_agent["relay"].task_description == "Find real contact emails"
    assert by_agent["outreach"].status == "running"


async def test_get_progress_scoped_to_tenant(db):
    tenant_a = await Tenant.create(name="Tenant A Progress", api_key="progress-key-a")
    user_a = await User.create(
        tenant_id=tenant_a.id, email="progress-a@example.com", hashed_password="hash"
    )
    tenant_b = await Tenant.create(name="Tenant B Progress", api_key="progress-key-b")

    await _seed_pipeline_with_progress(tenant_a, user_a)

    service = VoiceService(
        pipeline_repo=PipelineRunRepository(),
        step_log_repo=AgentStepLogRepository(),
        lead_repo=LeadRepository(),
    )
    progress_b = await service.get_progress(tenant_b.id)
    assert progress_b.pipelines == []

    progress_a = await service.get_progress(tenant_a.id)
    assert len(progress_a.pipelines) == 1
