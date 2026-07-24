"""Compass confirmation-gated outreach send: ask -> yes/no -> real SMTP send."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import httpx
import pytest

from config.constants import CompassCommandStatus, FlagColor, OutreachStatus
from models import CompassCommandLog, Lead, PipelineRun, Tenant, User
from repositories import CompassCommandLogRepository, LeadRepository
from schemas.voice import (
    CompassIntentDecision,
    OutreachSendDecision,
    VoiceIntentResponse,
    YesNoDecision,
)
from services import build_compass_agent
from services.agents.send_outreach_service import OutreachSendService
from services.tts_service import TtsService

_FAKE_MP3 = b"\xff\xfb\x90\x00" + b"\x00" * 32


def _working_tts() -> TtsService:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=_FAKE_MP3))
    return TtsService(
        api_key="test-key",
        default_voice_id="test-voice",
        http_client=httpx.AsyncClient(transport=transport),
    )


def _intent() -> VoiceIntentResponse:
    return VoiceIntentResponse(
        industry=None,
        location=None,
        target_count=None,
        company_size=None,
        keywords=[],
        confidence=0.9,
        missing_fields=[],
    )


async def _make_tenant_user() -> tuple[Tenant, User]:
    tenant = await Tenant.create(name="Confirm Co", api_key=f"confirm-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"confirm-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    return tenant, user


async def _make_pipeline(tenant: Tenant, user: User) -> PipelineRun:
    return await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS", "location": "US", "target_count": 5},
        status="completed",
    )


async def _make_lead(
    run: PipelineRun,
    *,
    flag: FlagColor,
    contact_email: str | None,
    sequence: dict | None,
    outreach_status: OutreachStatus = OutreachStatus.DRAFTED,
    company_name: str = "Acme Co",
) -> Lead:
    return await Lead.create(
        pipeline_run_id=run.id,
        company_name=company_name,
        website="https://acme.example",
        tech_stack=[],
        fit_score=80,
        flag=flag,
        contact_email=contact_email,
        sequence=sequence
        or {
            "touch_1": {"day": 1, "channel": "email", "subject": "Hi", "body": "Hello there."},
            "touch_2": {"day": 3, "channel": "email", "subject": "Re: Hi", "body": "Following up."},
            "touch_3": {"day": 7, "channel": "email", "subject": "Last", "body": "Closing loop."},
        },
        outreach_status=outreach_status,
    )


async def test_maybe_ask_confirmation_skipped_when_nothing_sendable(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.IN_PROGRESS,
        status_history=[],
        pipeline_run_id=run.id,
    )

    asked = await agent._maybe_ask_send_confirmation(log.id, run.id)
    assert asked is False

    refreshed = await CompassCommandLog.get(id=log.id)
    assert refreshed.status != CompassCommandStatus.AWAITING_CONFIRMATION


async def test_maybe_ask_confirmation_asks_real_count_and_sets_pending(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    lead_green = await _make_lead(
        run, flag=FlagColor.GREEN, contact_email="ceo@acme.example", sequence=None
    )
    lead_yellow = await _make_lead(
        run, flag=FlagColor.YELLOW, contact_email="ops@acme.example", sequence=None
    )
    # No email — should not count toward the sendable total.
    await _make_lead(run, flag=FlagColor.GREEN, contact_email=None, sequence=None)

    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.IN_PROGRESS,
        status_history=[],
        pipeline_run_id=run.id,
    )

    asked = await agent._maybe_ask_send_confirmation(log.id, run.id)
    assert asked is True

    refreshed = await CompassCommandLog.get(id=log.id)
    assert refreshed.status == CompassCommandStatus.AWAITING_CONFIRMATION
    assert refreshed.pending_action == {
        "action": "send_outreach_emails",
        "pipeline_run_id": run.id,
        "leads": [
            {"lead_id": lead_green.id, "company_name": "Acme Co", "flag": "green"},
            {"lead_id": lead_yellow.id, "company_name": "Acme Co", "flag": "yellow"},
        ],
    }


async def test_dispatch_yes_sends_and_resolves_pending(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    lead_with_email = await _make_lead(
        run, flag=FlagColor.GREEN, contact_email="ceo@acme.example", sequence=None
    )
    lead_no_email = await _make_lead(run, flag=FlagColor.YELLOW, contact_email=None, sequence=None)

    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    voice.resolve_outreach_selection = AsyncMock(
        return_value=OutreachSendDecision(applicable=True, send_all=True)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pipeline_run_id=run.id,
        pending_action={
            "action": "send_outreach_emails",
            "pipeline_run_id": run.id,
            "leads": [
                {
                    "lead_id": lead_with_email.id,
                    "company_name": "Acme Co",
                    "flag": "green",
                }
            ],
        },
    )

    sent_calls: list[tuple[str, str, str]] = []

    class _FakeEmailService:
        def send(self, to: str, subject: str, body: str) -> None:
            sent_calls.append((to, subject, body))

    import services.agents.send_outreach_service as send_outreach_module

    monkey_target = send_outreach_module.build_outreach_send_service
    send_outreach_module.build_outreach_send_service = lambda: OutreachSendService(
        lead_repo=LeadRepository(), email_service=_FakeEmailService()
    )
    try:
        response = await agent.dispatch("yes send it", tenant, user)
    finally:
        send_outreach_module.build_outreach_send_service = monkey_target

    assert response.command_id == log.id
    assert response.status == CompassCommandStatus.COMPLETED.value
    assert "sent 1" in response.spoken_reply.lower()
    assert "1 had no email" in response.spoken_reply.lower()

    assert len(sent_calls) == 1
    assert sent_calls[0][0] == "ceo@acme.example"

    await lead_with_email.refresh_from_db()
    await lead_no_email.refresh_from_db()
    assert lead_with_email.outreach_status == OutreachStatus.SENT
    assert lead_with_email.outreach_sent_at is not None
    assert lead_no_email.outreach_status == OutreachStatus.SKIPPED_NO_EMAIL

    refreshed_log = await CompassCommandLog.get(id=log.id)
    assert refreshed_log.status == CompassCommandStatus.COMPLETED
    assert refreshed_log.pending_action is None


async def test_dispatch_sends_only_the_selected_lead(db):
    """
    The real feature requested: "send to Acme but not Beta" — Compass must
    send to exactly the leads picked out, leaving the rest as untouched
    drafts, not a blanket all-or-nothing send.
    """
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    acme = await _make_lead(
        run,
        flag=FlagColor.GREEN,
        contact_email="ceo@acme.example",
        sequence=None,
        company_name="Acme Co",
    )
    beta = await _make_lead(
        run,
        flag=FlagColor.GREEN,
        contact_email="ceo@beta.example",
        sequence=None,
        company_name="Beta Co",
    )

    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    voice.resolve_outreach_selection = AsyncMock(
        return_value=OutreachSendDecision(
            applicable=True, send_all=False, send_lead_ids=[acme.id]
        )
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pipeline_run_id=run.id,
        pending_action={
            "action": "send_outreach_emails",
            "pipeline_run_id": run.id,
            "leads": [
                {"lead_id": acme.id, "company_name": "Acme Co", "flag": "green"},
                {"lead_id": beta.id, "company_name": "Beta Co", "flag": "green"},
            ],
        },
    )

    sent_calls: list[str] = []

    class _FakeEmailService:
        def send(self, to: str, subject: str, body: str) -> None:
            sent_calls.append(to)

    import services.agents.send_outreach_service as send_outreach_module

    monkey_target = send_outreach_module.build_outreach_send_service
    send_outreach_module.build_outreach_send_service = lambda: OutreachSendService(
        lead_repo=LeadRepository(), email_service=_FakeEmailService()
    )
    try:
        response = await agent.dispatch("send to Acme but not Beta", tenant, user)
    finally:
        send_outreach_module.build_outreach_send_service = monkey_target

    assert response.status == CompassCommandStatus.COMPLETED.value
    assert sent_calls == ["ceo@acme.example"]
    assert "left 1 lead" in response.spoken_reply.lower()

    await acme.refresh_from_db()
    await beta.refresh_from_db()
    assert acme.outreach_status == OutreachStatus.SENT
    assert beta.outreach_status == OutreachStatus.DRAFTED


async def test_dispatch_no_cancels_without_sending(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    lead = await _make_lead(run, flag=FlagColor.GREEN, contact_email="ceo@acme.example", sequence=None)

    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    voice.resolve_outreach_selection = AsyncMock(
        return_value=OutreachSendDecision(applicable=True, decline=True)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pipeline_run_id=run.id,
        pending_action={
            "action": "send_outreach_emails",
            "pipeline_run_id": run.id,
            "leads": [
                {"lead_id": lead.id, "company_name": "Acme Co", "flag": "green"}
            ],
        },
    )

    response = await agent.dispatch("no don't send anything", tenant, user)

    assert response.command_id == log.id
    assert response.status == CompassCommandStatus.COMPLETED.value
    assert "won't send" in response.spoken_reply.lower()

    await lead.refresh_from_db()
    assert lead.outreach_status == OutreachStatus.DRAFTED

    refreshed_log = await CompassCommandLog.get(id=log.id)
    assert refreshed_log.status == CompassCommandStatus.COMPLETED
    assert refreshed_log.pending_action is None


async def test_dispatch_ambiguous_reply_falls_through_to_normal_matching(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    lead = await _make_lead(
        run, flag=FlagColor.GREEN, contact_email="ceo@acme.example", sequence=None
    )

    voice = AsyncMock()
    voice.extract_intent = AsyncMock(return_value=_intent())
    voice.resolve_outreach_selection = AsyncMock(
        return_value=OutreachSendDecision(applicable=False)
    )
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(capability="list_capabilities", confidence=0.9)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="find me leads",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pipeline_run_id=run.id,
        pending_action={
            "action": "send_outreach_emails",
            "pipeline_run_id": run.id,
            "leads": [
                {"lead_id": lead.id, "company_name": "Acme Co", "flag": "green"}
            ],
        },
    )

    # Ambiguous ("what can you do") is a real, unrelated capability match —
    # the pending confirmation must stay open, not get silently resolved.
    response = await agent.dispatch("what can you do compass", tenant, user)
    assert response.command_id != log.id

    still_pending = await CompassCommandLog.get(id=log.id)
    assert still_pending.status == CompassCommandStatus.AWAITING_CONFIRMATION


async def test_dispatch_delete_pipeline_asks_before_deleting(db):
    """Deleting must never happen on the first ask — same confirmation gate
    as sending outreach, regardless of how confident the router was."""
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)

    voice = AsyncMock()
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability="delete_pipeline",
            pipeline_id=run.id,
            confidence=0.9,
            suggested_reply="Sure, let me check on that.",
        )
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    response = await agent.dispatch("delete this pipeline", tenant, user)

    assert response.status == CompassCommandStatus.AWAITING_CONFIRMATION.value
    assert "permanently delete" in response.spoken_reply.lower()
    assert "can't be undone" in response.spoken_reply.lower()

    assert await PipelineRun.get_or_none(id=run.id) is not None

    log = await CompassCommandLog.get(id=response.command_id)
    assert log.status == CompassCommandStatus.AWAITING_CONFIRMATION
    assert log.pending_action["action"] == "delete_pipelines"
    assert log.pending_action["pipeline_ids"] == [run.id]


async def test_dispatch_delete_pipeline_confirmed_actually_deletes(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)
    lead = await _make_lead(
        run, flag=FlagColor.GREEN, contact_email="ceo@acme.example", sequence=None
    )

    voice = AsyncMock()
    voice.resolve_yes_no = AsyncMock(
        return_value=YesNoDecision(applicable=True, confirmed=True)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    log = await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="delete this pipeline",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pending_action={
            "action": "delete_pipelines",
            "pipeline_ids": [run.id],
            "question": "This will permanently delete your pipeline. Should I go ahead?",
        },
    )

    response = await agent.dispatch("yes go ahead", tenant, user)

    assert response.command_id == log.id
    assert response.status == CompassCommandStatus.COMPLETED.value
    assert "deleted 1 pipeline" in response.spoken_reply.lower()

    assert await PipelineRun.get_or_none(id=run.id) is None
    assert await Lead.get_or_none(id=lead.id) is None  # cascades at the DB level

    refreshed_log = await CompassCommandLog.get(id=log.id)
    assert refreshed_log.status == CompassCommandStatus.COMPLETED
    assert refreshed_log.pending_action is None


async def test_dispatch_delete_pipeline_declined_keeps_it(db):
    tenant, user = await _make_tenant_user()
    run = await _make_pipeline(tenant, user)

    voice = AsyncMock()
    voice.resolve_yes_no = AsyncMock(
        return_value=YesNoDecision(applicable=True, confirmed=False)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    await CompassCommandLogRepository().create(
        tenant_id=tenant.id,
        user_id=user.id,
        transcript="delete this pipeline",
        status=CompassCommandStatus.AWAITING_CONFIRMATION,
        status_history=[],
        pending_action={
            "action": "delete_pipelines",
            "pipeline_ids": [run.id],
            "question": "This will permanently delete your pipeline. Should I go ahead?",
        },
    )

    response = await agent.dispatch("no don't", tenant, user)

    assert response.status == CompassCommandStatus.COMPLETED.value
    assert "won't delete" in response.spoken_reply.lower()
    assert await PipelineRun.get_or_none(id=run.id) is not None


async def test_dispatch_delete_all_pipelines_deletes_everything_for_tenant_only(db):
    tenant, user = await _make_tenant_user()
    run1 = await _make_pipeline(tenant, user)
    run2 = await _make_pipeline(tenant, user)
    other_tenant, other_user = await _make_tenant_user()
    other_run = await _make_pipeline(other_tenant, other_user)

    voice = AsyncMock()
    voice.route_capability = AsyncMock(
        return_value=CompassIntentDecision(
            capability="delete_all_pipelines",
            confidence=0.9,
            suggested_reply="Sure.",
        )
    )
    voice.resolve_yes_no = AsyncMock(
        return_value=YesNoDecision(applicable=True, confirmed=True)
    )
    agent = build_compass_agent(voice_service=voice, tts_service=_working_tts(), narrate=False)

    ask = await agent.dispatch("delete all the pipelines", tenant, user)
    assert ask.status == CompassCommandStatus.AWAITING_CONFIRMATION.value
    assert "all 2" in ask.spoken_reply.lower()
    assert await PipelineRun.get_or_none(id=run1.id) is not None

    confirmed = await agent.dispatch("yes", tenant, user)
    assert confirmed.status == CompassCommandStatus.COMPLETED.value
    assert "deleted 2 pipeline" in confirmed.spoken_reply.lower()

    assert await PipelineRun.get_or_none(id=run1.id) is None
    assert await PipelineRun.get_or_none(id=run2.id) is None
    # Tenant-scoped delete must never touch another tenant's data.
    assert await PipelineRun.get_or_none(id=other_run.id) is not None
