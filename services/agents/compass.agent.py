"""Compass orchestrator — listen, match, dispatch, narrate. Never owns SQL."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import uuid4

from config.capabilities import get_capability
from config.constants import (
    AGENT_NAMES,
    AgentName,
    CompassCommandStatus,
    PipelineRunStatus,
    get_persona,
)
from models.compass_command_log import CompassCommandLog
from models.tenant import Tenant
from models.user import User
from repositories import (
    AgentStepLogRepository,
    CompassCommandLogRepository,
    LeadRepository,
    PipelineRunRepository,
)
from schemas.pipeline import PipelineCreateRequest
from schemas.voice import CompassCommandResponse, CompassIntentDecision
from services.capability_registry_service import (
    CapabilityMatch,
    CapabilityRegistryService,
)
from services.crm_service import CrmService
from services.export_service import ExportService
from services.lead_service import LeadService
from services.pipeline_service import PipelineService
from services.tenant_service import TenantService
from services.tts_service import TtsService
from services.voice_service import VoiceService

logger = logging.getLogger("leadforge.compass")

_TERMINAL_PIPELINE = frozenset(
    {
        PipelineRunStatus.COMPLETED.value,
        PipelineRunStatus.FAILED.value,
        PipelineRunStatus.CANCELLED.value,
        "completed",
        "failed",
        "cancelled",
    }
)

# Module-level, not per-instance: FastAPI builds a fresh CompassAgent for
# every request (get_compass_agent has no caching), so a set held on `self`
# is only reachable via that request's local variable — once the endpoint
# returns and the instance is garbage-collected, asyncio drops its only
# strong reference to the follow/narration task too and silently kills it
# mid-flight (asyncio only keeps a *weak* ref to running tasks), leaving the
# CompassCommandLog stuck IN_PROGRESS forever even though the pipeline
# itself finished. Keeping the set at module scope gives every follow task
# a strong reference that outlives the request.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def build_compass_agent(
    *,
    voice_service: VoiceService | None = None,
    capability_registry: CapabilityRegistryService | None = None,
    pipeline_service: PipelineService | None = None,
    lead_service: LeadService | None = None,
    export_service: ExportService | None = None,
    crm_service: CrmService | None = None,
    tenant_service: TenantService | None = None,
    tts_service: TtsService | None = None,
    command_log_repo: CompassCommandLogRepository | None = None,
    step_log_repo: AgentStepLogRepository | None = None,
    pipeline_repo: PipelineRunRepository | None = None,
    narrate: bool = True,
) -> "CompassAgent":
    from services import (
        build_capability_registry_service,
        build_pipeline_service,
        build_tts_service,
        build_voice_service,
    )

    pipeline = pipeline_service or build_pipeline_service()
    leads = lead_service or LeadService(
        lead_repo=LeadRepository(),
        pipeline_repo=PipelineRunRepository(),
    )
    return CompassAgent(
        voice_service=voice_service or build_voice_service(),
        capability_registry=capability_registry
        or build_capability_registry_service(),
        pipeline_service=pipeline,
        lead_service=leads,
        export_service=export_service
        or ExportService(
            lead_repo=LeadRepository(),
            pipeline_repo=PipelineRunRepository(),
        ),
        crm_service=crm_service
        or CrmService(
            lead_repo=LeadRepository(),
            pipeline_repo=PipelineRunRepository(),
        ),
        tenant_service=tenant_service or TenantService(),
        tts_service=tts_service or build_tts_service(),
        command_log_repo=command_log_repo or CompassCommandLogRepository(),
        step_log_repo=step_log_repo or AgentStepLogRepository(),
        pipeline_repo=pipeline_repo or PipelineRunRepository(),
        narrate=narrate,
    )


class CompassAgent:
    """
    Voice front-end orchestrator.

    Match logic stays in CapabilityRegistryService; this agent only dispatches
    and narrates.
    """

    def __init__(
        self,
        *,
        voice_service: VoiceService,
        capability_registry: CapabilityRegistryService,
        pipeline_service: PipelineService,
        lead_service: LeadService,
        export_service: ExportService,
        crm_service: CrmService,
        tenant_service: TenantService,
        tts_service: TtsService,
        command_log_repo: CompassCommandLogRepository,
        step_log_repo: AgentStepLogRepository,
        pipeline_repo: PipelineRunRepository,
        narrate: bool = True,
    ) -> None:
        self._voice = voice_service
        self._registry = capability_registry
        self._pipelines = pipeline_service
        self._leads = lead_service
        self._export = export_service
        self._crm = crm_service
        self._tenant = tenant_service
        self._tts = tts_service
        self._commands = command_log_repo
        self._steps = step_log_repo
        self._pipeline_repo = pipeline_repo
        self._narrate = narrate

    async def dispatch(
        self,
        transcript: str,
        tenant: Tenant,
        user: User,
    ) -> CompassCommandResponse:
        response = await self._dispatch_inner(transcript, tenant, user)
        catch_up = await self._catch_up_prefix(tenant)
        if catch_up:
            response.spoken_reply = f"{catch_up} {response.spoken_reply}".strip()
        self._reserve_reply_audio(response)
        return response

    def _reserve_reply_audio(self, response: CompassCommandResponse) -> None:
        """
        Gives THIS reply its own audio cache key, distinct from the
        command's own id (which now stays stable across an entire multi-turn
        thread) and from any pipeline-narration audio sharing that same
        command. Only the text is cached here — cheap, no ElevenLabs call —
        so the ack path stays fast; the audio route synthesizes lazily on
        first fetch.
        """
        if response.command_id is None or not response.spoken_reply:
            return
        audio_key = f"{response.command_id}:{uuid4().hex[:8]}"
        self._tts.store_text(audio_key, response.spoken_reply)
        response.audio_id = audio_key

    async def _catch_up_prefix(self, tenant: Tenant) -> str | None:
        """
        Proactively surfaces pipelines that finished since we last told the
        user about them — Compass shouldn't wait to be explicitly asked
        "is it done yet" before sharing news it already has.
        """
        pending = await self._commands.find_unannounced_completions(tenant.id)
        if not pending:
            return None

        lines: list[str] = []
        for log in pending:
            await self._commands.mark_announced(log.id)
            if log.pipeline_run_id is None:
                continue
            run = await self._pipeline_repo.get_by_id(log.pipeline_run_id)
            if run is None:
                continue
            label = (run.icp_input or {}).get("industry") or "that pipeline"
            if str(run.status) in ("failed", "cancelled"):
                lines.append(f"your {label} pipeline {run.status}")
                continue
            try:
                leads = await self._leads.list_pipeline_leads(
                    tenant_id=tenant.id, pipeline_id=run.id
                )
            except Exception:  # noqa: BLE001
                leads = []
            green = sum(1 for lead in leads if str(lead.flag) == "green")
            detail = f"{len(leads)} leads"
            if green:
                detail += f" ({green} green)"
            lines.append(f"your {label} pipeline finished — {detail}")

        if not lines:
            return None
        return "Quick update: " + "; also, ".join(lines) + "."

    async def _dispatch_inner(
        self,
        transcript: str,
        tenant: Tenant,
        user: User,
    ) -> CompassCommandResponse:
        pending_confirmation = await self._commands.find_latest_awaiting_confirmation(
            tenant.id
        )
        if pending_confirmation is not None:
            resolved = await self._resolve_confirmation(pending_confirmation, transcript)
            if resolved is not None:
                return resolved

        pending_clarification = await self._commands.find_latest_awaiting_clarification(
            tenant.id
        )
        if pending_clarification is not None:
            resolved = await self._resolve_clarification(
                pending_clarification, transcript, tenant, user
            )
            if resolved is not None:
                return resolved

        log = await self._commands.create(
            tenant_id=tenant.id,
            user_id=user.id,
            transcript=transcript,
            status=CompassCommandStatus.RECEIVED,
            status_history=[
                {
                    "status": CompassCommandStatus.RECEIVED.value,
                    "at": _utcnow_iso(),
                }
            ],
        )

        decision = await self._voice.route_capability(transcript)
        intent_dict: dict[str, Any] = {
            **decision.model_dump(),
            "transcript": transcript,
        }
        match = await self._build_match(decision, tenant)

        if match is None:
            await self._commands.update_status(
                log.id, CompassCommandStatus.UNRECOGNIZED
            )
            return CompassCommandResponse(
                spoken_reply=decision.suggested_reply or self._fallback_reply(),
                status=CompassCommandStatus.UNRECOGNIZED.value,
                pipeline_run_id=None,
                command_id=log.id,
            )

        await self._commands.update_status(
            log.id,
            CompassCommandStatus.RECEIVED,
            matched_capability=match.key,
        )

        if match.missing_fields:
            await self._commands.update_status(
                log.id, CompassCommandStatus.AWAITING_CLARIFICATION
            )
            await self._commands.set_pending_action(
                log.id,
                {
                    "action": "fill_capability_fields",
                    "capability": match.key,
                    "filled_fields": match.filled_fields,
                    "conversation": [transcript],
                },
            )
            clarify_reply = await self._voice.compose_clarifying_reply(
                capability_key=match.key,
                known_fields=match.filled_fields,
                missing_fields=match.missing_fields,
            )
            return CompassCommandResponse(
                spoken_reply=clarify_reply,
                status=CompassCommandStatus.AWAITING_CLARIFICATION.value,
                pipeline_run_id=None,
                command_id=log.id,
            )

        return await self._execute_match(
            match, log, intent_dict, tenant, user, ack=decision.suggested_reply
        )

    async def _execute_match(
        self,
        match: CapabilityMatch,
        log: CompassCommandLog,
        intent_dict: dict[str, Any],
        tenant: Tenant,
        user: User,
        *,
        ack: str | None = None,
    ) -> CompassCommandResponse:
        """Runs a fully-resolved capability (ack -> dispatch -> handler ->
        narrate/finish), shared by both a fresh one-shot command and a
        multi-turn command that just finished being clarified."""
        ack = ack or self._fallback_reply()
        await self._commands.update_status(
            log.id, CompassCommandStatus.ACKNOWLEDGED, matched_capability=match.key
        )
        await self._commands.update_status(
            log.id, CompassCommandStatus.DISPATCHED
        )

        pipeline_run_id: int | None = None
        final_status = CompassCommandStatus.COMPLETED
        spoken = ack

        try:
            result = await self._invoke_handler(
                match, tenant=tenant, user=user, intent=intent_dict
            )

            needs_confirmation = result.get("needs_confirmation")
            if needs_confirmation:
                # A handler that wants to gate on a yes/no before actually
                # acting (e.g. a destructive delete) — don't mark this
                # dispatched/completed, leave the question open instead.
                await self._commands.update_status(
                    log.id, CompassCommandStatus.AWAITING_CONFIRMATION
                )
                await self._commands.set_pending_action(
                    log.id,
                    {
                        "action": needs_confirmation["action"],
                        **needs_confirmation["pending_action_data"],
                    },
                )
                return CompassCommandResponse(
                    spoken_reply=str(result.get("spoken_extra") or ack),
                    status=CompassCommandStatus.AWAITING_CONFIRMATION.value,
                    pipeline_run_id=None,
                    command_id=log.id,
                )

            pipeline_run_id = result.get("pipeline_run_id")
            if result.get("spoken_extra"):
                # A generic "I'll go ahead and do that now" ack glued in front
                # of a handler's own answer reads as a flat contradiction when
                # that answer turns out to be "there's nothing to do" — let a
                # handler opt out of the ack entirely for exactly that case.
                if result.get("suppress_ack"):
                    spoken = str(result["spoken_extra"])
                else:
                    spoken = f"{ack} {result['spoken_extra']}".strip()

            if pipeline_run_id is not None:
                await self._commands.update_status(
                    log.id,
                    CompassCommandStatus.IN_PROGRESS,
                    pipeline_run_id=pipeline_run_id,
                )
                final_status = CompassCommandStatus.IN_PROGRESS
                if self._narrate and match.key == "run_pipeline":
                    task = asyncio.create_task(
                        self._follow_pipeline(log.id, int(pipeline_run_id)),
                        name=f"compass-follow-{pipeline_run_id}",
                    )
                    _BACKGROUND_TASKS.add(task)
                    task.add_done_callback(_BACKGROUND_TASKS.discard)
            else:
                await self._commands.update_status(
                    log.id, CompassCommandStatus.COMPLETED
                )
                final_status = CompassCommandStatus.COMPLETED
        except Exception as exc:  # noqa: BLE001
            logger.exception("Compass dispatch failed: %s", exc)
            await self._commands.update_status(
                log.id, CompassCommandStatus.FAILED
            )
            # AppException subclasses carry a real, user-safe message (the
            # same text the REST API itself returns in its error envelope) —
            # surface that specific reason instead of a generic catch-all,
            # so "cancel a pipeline that's already completed" says exactly
            # that rather than a vague "something went wrong".
            from exceptions.custom_exception import AppException

            detail = (
                exc.message
                if isinstance(exc, AppException)
                else "I've logged the error"
            )
            return CompassCommandResponse(
                spoken_reply=f"Sir, that didn't go through — {detail}.",
                status=CompassCommandStatus.FAILED.value,
                pipeline_run_id=None,
                command_id=log.id,
            )

        return CompassCommandResponse(
            spoken_reply=spoken,
            status=final_status.value,
            pipeline_run_id=str(pipeline_run_id) if pipeline_run_id else None,
            command_id=log.id,
        )

    async def _resolve_clarification(
        self,
        pending: CompassCommandLog,
        transcript: str,
        tenant: Tenant,
        user: User,
    ) -> CompassCommandResponse | None:
        """
        Continues an in-progress, multi-turn command: hands the whole thread
        (previously confirmed fields + conversation so far) to the router and
        lets it decide, in one call, whether this message fills in the rest
        of the SAME request or is the user moving on to something else.
        Returns None only if the pending state itself is unusable, in which
        case dispatch() falls through to a completely fresh command.
        """
        pending_data = pending.pending_action or {}
        capability_key = pending_data.get("capability")
        previous_fields: dict[str, Any] = dict(pending_data.get("filled_fields") or {})
        conversation: list[str] = list(pending_data.get("conversation") or [])
        entry = get_capability(capability_key) if capability_key else None
        if entry is None:
            await self._commands.set_pending_action(pending.id, None)
            return None

        decision = await self._voice.route_capability(
            transcript,
            conversation=conversation,
            known_capability=capability_key,
            known_fields=previous_fields,
        )

        if decision.capability not in ("unrecognized", capability_key):
            # The model itself decided this is a different, unrelated request
            # — close the open question honestly (don't silently overwrite
            # it) and let dispatch() start a completely fresh command for
            # whatever the user actually just asked.
            await self._commands.update_status(
                pending.id, CompassCommandStatus.COMPLETED
            )
            await self._commands.set_pending_action(pending.id, None)
            return None

        conversation.append(transcript)

        if decision.capability == "unrecognized":
            # Doesn't fit even with the full thread as context — keep the
            # original request open and nudge with an authoritative
            # clarifying question (still needs whatever was missing before).
            still_missing = await self._finalize_match(
                capability_key, entry, dict(previous_fields), decision.confidence, tenant
            )
            await self._commands.set_pending_action(
                pending.id,
                {
                    "action": "fill_capability_fields",
                    "capability": capability_key,
                    "filled_fields": previous_fields,
                    "conversation": conversation,
                },
            )
            clarify_reply = await self._voice.compose_clarifying_reply(
                capability_key=capability_key,
                known_fields=previous_fields,
                missing_fields=still_missing.missing_fields,
            )
            return CompassCommandResponse(
                spoken_reply=clarify_reply,
                status=CompassCommandStatus.AWAITING_CLARIFICATION.value,
                pipeline_run_id=None,
                command_id=pending.id,
            )

        filled = self._extract_fields(decision)
        match = await self._finalize_match(
            capability_key, entry, filled, decision.confidence, tenant
        )
        intent_dict: dict[str, Any] = {**decision.model_dump(), "transcript": transcript}

        if match.missing_fields:
            await self._commands.update_status(
                pending.id,
                CompassCommandStatus.AWAITING_CLARIFICATION,
                matched_capability=capability_key,
            )
            await self._commands.set_pending_action(
                pending.id,
                {
                    "action": "fill_capability_fields",
                    "capability": capability_key,
                    "filled_fields": match.filled_fields,
                    "conversation": conversation,
                },
            )
            clarify_reply = await self._voice.compose_clarifying_reply(
                capability_key=capability_key,
                known_fields=match.filled_fields,
                missing_fields=match.missing_fields,
            )
            return CompassCommandResponse(
                spoken_reply=clarify_reply,
                status=CompassCommandStatus.AWAITING_CLARIFICATION.value,
                pipeline_run_id=None,
                command_id=pending.id,
            )

        await self._commands.set_pending_action(pending.id, None)
        return await self._execute_match(
            match, pending, intent_dict, tenant, user, ack=decision.suggested_reply
        )

    async def _build_match(
        self, decision: CompassIntentDecision, tenant: Tenant
    ) -> CapabilityMatch | None:
        """
        Builds the same CapabilityMatch shape _invoke_handler already expects,
        now sourced from the LLM router's decision instead of keyword scoring.
        """
        if decision.capability == "unrecognized":
            return None

        entry = get_capability(decision.capability)
        if entry is None:
            return None

        filled = self._extract_fields(decision)
        return await self._finalize_match(
            decision.capability, entry, filled, decision.confidence, tenant
        )

    @staticmethod
    def _extract_fields(decision: CompassIntentDecision) -> dict[str, Any]:
        """Pulls the real, non-empty slot values out of a router decision."""
        filled: dict[str, Any] = {}
        for name in (
            "industry",
            "company_size",
            "location",
            "keywords",
            "target_count",
            "pipeline_id",
            "pipeline_name",
            "lead_id",
            "lead_name",
            "flag",
        ):
            value = getattr(decision, name, None)
            if value is None:
                continue
            if isinstance(value, (list, dict)) and len(value) == 0:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            filled[name] = value
        return filled

    async def _resolve_pipeline_by_name(
        self, tenant_id: int, name: str
    ) -> int | None:
        """Best-effort match of a spoken pipeline reference (e.g. 'the
        fintech pipeline') to a real id, by its industry label — most
        recent match wins when more than one is close."""
        needle = name.strip().lower()
        if not needle:
            return None
        runs = await self._pipelines.list_pipelines(tenant_id, limit=50)
        for run in runs:
            label = str((run.icp_input or {}).get("industry") or "").strip().lower()
            if label and (needle in label or label in needle):
                return run.id
        return None

    async def _resolve_lead_by_name(
        self, tenant_id: int, name: str, *, pipeline_id: int | None
    ) -> int | None:
        """Best-effort match of a spoken lead reference (e.g. 'the Acme
        lead') to a real id, by company name — scoped to one pipeline when
        known, else searched across the tenant's recent pipelines."""
        needle = name.strip().lower()
        if not needle:
            return None
        pipeline_ids: list[int]
        if pipeline_id is not None:
            pipeline_ids = [pipeline_id]
        else:
            runs = await self._pipelines.list_pipelines(tenant_id, limit=10)
            pipeline_ids = [r.id for r in runs]
        for pid in pipeline_ids:
            try:
                leads = await self._leads.list_pipeline_leads(
                    tenant_id=tenant_id, pipeline_id=pid
                )
            except Exception:  # noqa: BLE001
                continue
            for lead in leads:
                company = str(lead.company_name or "").strip().lower()
                if company and (needle in company or company in needle):
                    return lead.id
        return None

    async def _finalize_match(
        self,
        key: str,
        entry: dict[str, Any],
        filled: dict[str, Any],
        score: float,
        tenant: Tenant,
    ) -> CapabilityMatch:
        """Computes missing fields (with name-reference and most-recent-
        pipeline auto-resolve fallbacks) and builds the CapabilityMatch
        _invoke_handler already expects."""
        pipeline_name = filled.pop("pipeline_name", None)
        if "pipeline_id" not in filled and pipeline_name:
            resolved = await self._resolve_pipeline_by_name(
                tenant.id, str(pipeline_name)
            )
            if resolved is not None:
                filled["pipeline_id"] = resolved

        lead_name = filled.pop("lead_name", None)
        if "lead_id" not in filled and lead_name:
            resolved = await self._resolve_lead_by_name(
                tenant.id, str(lead_name), pipeline_id=filled.get("pipeline_id")
            )
            if resolved is not None:
                filled["lead_id"] = resolved

        missing = [f for f in entry["required_fields"] if f not in filled]

        # Most commands implicitly mean "my current/most recent pipeline" —
        # don't force the user to know or repeat a numeric pipeline_id.
        if "pipeline_id" in missing:
            recent = await self._pipelines.list_pipelines(tenant.id, limit=1)
            if recent:
                filled["pipeline_id"] = recent[0].id
                missing = [f for f in missing if f != "pipeline_id"]

        return CapabilityMatch(
            key=key,
            capability=entry,
            missing_fields=missing,
            filled_fields=filled,
            score=score,
        )

    async def _resolve_confirmation(
        self, pending: CompassCommandLog, transcript: str
    ) -> CompassCommandResponse | None:
        """Routes an open confirmation to the resolver for its action type."""
        action = (pending.pending_action or {}).get("action")
        if action == "delete_pipelines":
            return await self._resolve_delete_confirmation(pending, transcript)
        return await self._resolve_outreach_confirmation(pending, transcript)

    async def _resolve_delete_confirmation(
        self, pending: CompassCommandLog, transcript: str
    ) -> CompassCommandResponse | None:
        """
        Interpret ``transcript`` as an answer to a pending pipeline-deletion
        confirmation. Returns None to fall through to normal capability
        matching when the reply clearly isn't answering this question.
        """
        pipeline_ids: list[int] = list(
            (pending.pending_action or {}).get("pipeline_ids") or []
        )
        question = str(
            (pending.pending_action or {}).get("question")
            or "Should I delete these pipelines?"
        )

        if not pipeline_ids:
            await self._commands.update_status(
                pending.id, CompassCommandStatus.COMPLETED
            )
            await self._commands.set_pending_action(pending.id, None)
            return CompassCommandResponse(
                spoken_reply="Sir, I don't have a pending action to confirm anymore.",
                status=CompassCommandStatus.COMPLETED.value,
                pipeline_run_id=None,
                command_id=pending.id,
            )

        decision = await self._voice.resolve_yes_no(transcript, question)

        if not decision.applicable:
            return None

        if not decision.confirmed:
            await self._commands.update_status(
                pending.id, CompassCommandStatus.COMPLETED
            )
            await self._commands.set_pending_action(pending.id, None)
            return CompassCommandResponse(
                spoken_reply="Understood — I won't delete anything.",
                status=CompassCommandStatus.COMPLETED.value,
                pipeline_run_id=None,
                command_id=pending.id,
            )

        deleted = await self._pipelines.delete_pipelines(
            pending.tenant_id, pipeline_ids
        )
        plural = "s" if deleted != 1 else ""
        spoken = f"Done — deleted {deleted} pipeline{plural} and everything under it."

        await self._commands.update_status(
            pending.id, CompassCommandStatus.COMPLETED
        )
        await self._commands.set_pending_action(pending.id, None)
        return CompassCommandResponse(
            spoken_reply=spoken,
            status=CompassCommandStatus.COMPLETED.value,
            pipeline_run_id=None,
            command_id=pending.id,
        )

    async def _resolve_outreach_confirmation(
        self, pending: CompassCommandLog, transcript: str
    ) -> CompassCommandResponse | None:
        """
        Interpret ``transcript`` as an answer to ``pending``'s open
        send-outreach question — real language understanding of which leads
        to send to (by name, "all", "none", or "X but not Y"), not just a
        blanket yes/no. Returns None to fall through to normal capability
        matching when the reply clearly isn't answering this question.
        """
        action = (pending.pending_action or {}).get("action")
        pipeline_run_id = (pending.pending_action or {}).get("pipeline_run_id")
        leads: list[dict[str, Any]] = list(
            (pending.pending_action or {}).get("leads") or []
        )

        if action != "send_outreach_emails" or pipeline_run_id is None or not leads:
            await self._commands.update_status(
                pending.id, CompassCommandStatus.COMPLETED
            )
            await self._commands.set_pending_action(pending.id, None)
            return CompassCommandResponse(
                spoken_reply="Sir, I don't have a pending action to confirm anymore.",
                status=CompassCommandStatus.COMPLETED.value,
                pipeline_run_id=None,
                command_id=pending.id,
            )

        decision = await self._voice.resolve_outreach_selection(transcript, leads)

        if not decision.applicable:
            return None

        if decision.decline:
            await self._commands.update_status(
                pending.id, CompassCommandStatus.COMPLETED
            )
            await self._commands.set_pending_action(pending.id, None)
            return CompassCommandResponse(
                spoken_reply=(
                    "Understood — I won't send anything. "
                    "Let me know if you change your mind."
                ),
                status=CompassCommandStatus.COMPLETED.value,
                pipeline_run_id=str(pipeline_run_id),
                command_id=pending.id,
            )

        lead_ids: list[int] | None = None
        if not decision.send_all:
            lead_ids = decision.send_lead_ids
            if not lead_ids:
                # Couldn't confidently resolve which leads were meant — leave
                # the question open rather than silently doing nothing.
                return None

        from services.agents.send_outreach_service import build_outreach_send_service

        sender = build_outreach_send_service()
        try:
            result = await sender.send_touch_one(
                pipeline_run_id=int(pipeline_run_id), lead_ids=lead_ids
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "outreach send failed pipeline_run_id=%s", pipeline_run_id
            )
            await self._commands.update_status(
                pending.id, CompassCommandStatus.FAILED
            )
            await self._commands.set_pending_action(pending.id, None)
            return CompassCommandResponse(
                spoken_reply=(
                    "Sir, I hit a snag sending those emails — I've logged the error."
                ),
                status=CompassCommandStatus.FAILED.value,
                pipeline_run_id=str(pipeline_run_id),
                command_id=pending.id,
            )

        plural = "s" if result.sent != 1 else ""
        spoken = f"Sent {result.sent} outreach email{plural}."
        if result.skipped_no_email:
            spoken += f" {result.skipped_no_email} had no email on file."
        if result.failed:
            spoken += f" {result.failed} failed to send."
        if lead_ids is not None:
            left = len(leads) - len(lead_ids)
            if left > 0:
                left_plural = "s" if left != 1 else ""
                spoken += f" Left {left} lead{left_plural} as drafts for later."

        await self._commands.update_status(
            pending.id, CompassCommandStatus.COMPLETED
        )
        await self._commands.set_pending_action(pending.id, None)
        if self._narrate:
            await self._publish_narration(
                int(pipeline_run_id),
                spoken,
                {"agent": "orchestrator", "status": "send_result"},
                command_log_id=pending.id,
            )
        return CompassCommandResponse(
            spoken_reply=spoken,
            status=CompassCommandStatus.COMPLETED.value,
            pipeline_run_id=str(pipeline_run_id),
            command_id=pending.id,
        )

    async def _invoke_handler(
        self,
        match: CapabilityMatch,
        *,
        tenant: Tenant,
        user: User,
        intent: dict[str, Any],
    ) -> dict[str, Any]:
        key = match.key
        fields = match.filled_fields

        if key == "run_pipeline":
            request = PipelineCreateRequest(
                industry=str(fields.get("industry") or ""),
                company_size=str(fields.get("company_size") or "any"),
                location=str(fields.get("location") or ""),
                keywords=list(fields.get("keywords") or []),
                target_count=int(fields["target_count"]),
                force_empty_candidates=bool(
                    intent.get("force_empty_candidates", False)
                ),
            )
            run = await self._pipelines.create_pipeline(
                tenant_id=tenant.id,
                user_id=user.id,
                request=request,
                defer_execution=True,
            )
            return {"pipeline_run_id": run.id}

        if key == "check_pipeline_status":
            detail = await self._pipelines.get_pipeline_detail(
                int(fields["pipeline_id"]), tenant.id
            )
            return {
                "spoken_extra": (
                    f"Your {_pipeline_label(detail)} is {detail.status}."
                )
            }

        if key == "list_recent_pipelines":
            runs = await self._pipelines.list_pipelines(tenant.id, limit=5)
            if not runs:
                return {"spoken_extra": "You have no recent pipeline runs."}
            parts = [f"{_pipeline_label(r)} ({r.status})" for r in runs]
            return {
                "spoken_extra": "Recent runs: " + ", ".join(parts) + "."
            }

        if key == "cancel_pipeline":
            run = await self._pipelines.cancel_pipeline(
                int(fields["pipeline_id"]), tenant.id
            )
            return {
                "pipeline_run_id": run.id,
                "spoken_extra": f"Your {_pipeline_label(run)} is cancelled.",
            }

        if key in {"delete_pipeline", "delete_all_pipelines"}:
            if key == "delete_pipeline":
                pipeline_id = fields.get("pipeline_id")
                if pipeline_id is None:
                    return {
                        "spoken_extra": "I don't know which pipeline to delete.",
                        "suppress_ack": True,
                    }
                run = await self._pipeline_repo.find_by_id_and_tenant(
                    tenant.id, int(pipeline_id)
                )
                if run is None:
                    return {
                        "spoken_extra": "I couldn't find that pipeline.",
                        "suppress_ack": True,
                    }
                pipeline_ids = [run.id]
                question = (
                    f"This will permanently delete your {_pipeline_label(run)} "
                    "and its leads — this can't be undone. Should I go ahead?"
                )
            else:
                runs = await self._pipeline_repo.list_by_tenant(
                    tenant.id, limit=1000
                )
                if not runs:
                    return {
                        "spoken_extra": "You don't have any pipelines to delete.",
                        "suppress_ack": True,
                    }
                pipeline_ids = [r.id for r in runs]
                question = (
                    f"This will permanently delete all {len(runs)} of your "
                    "pipelines and their leads — this can't be undone. "
                    "Should I go ahead?"
                )

            # Never delete on the first ask — always route through the same
            # confirmation gate as sending outreach, regardless of how
            # confident the router was about the request.
            return {
                "needs_confirmation": {
                    "action": "delete_pipelines",
                    "pending_action_data": {
                        "pipeline_ids": pipeline_ids,
                        "question": question,
                    },
                },
                "spoken_extra": question,
                "suppress_ack": True,
            }

        if key == "stream_pipeline_progress":
            pid = int(fields["pipeline_id"])
            return {
                "pipeline_run_id": pid,
                "spoken_extra": (
                    f"Subscribe to the live stream for pipeline {pid}."
                ),
            }

        if key in {"read_top_leads", "filter_leads_by_flag"}:
            leads = await self._leads.list_pipeline_leads(
                tenant_id=tenant.id,
                pipeline_id=int(fields["pipeline_id"]),
                sort="fit_score",
                flag=fields.get("flag"),
            )
            if not leads:
                return {"spoken_extra": "No leads matched that request."}
            top = leads[:5]
            bits = [
                f"{lead.company_name} ({lead.flag}, scored {lead.fit_score}"
                + (", has email" if lead.contact_email else ", no email")
                + ")"
                for lead in top
            ]
            extra = f"Leads: {'; '.join(bits)}."
            if len(leads) > len(top):
                extra += f" {len(leads)} total — ask for a specific one by name for full details."
            return {"spoken_extra": extra}

        if key == "get_lead_detail":
            lead = await self._leads.get_lead_detail(
                tenant_id=tenant.id, lead_id=int(fields["lead_id"])
            )
            return {
                "spoken_extra": (
                    f"{lead.company_name}: score {lead.fit_score}, "
                    f"flag {lead.flag}. {lead.reasoning or ''}"
                ).strip()
            }

        if key == "reenrich_lead":
            lead = await self._leads.reenrich_lead(
                tenant_id=tenant.id, lead_id=int(fields["lead_id"])
            )
            return {
                "spoken_extra": (
                    f"Re-enriched {lead.company_name}. Atlas is done."
                )
            }

        if key == "export_csv":
            await self._export.export_csv(
                tenant_id=tenant.id,
                pipeline_run_id=int(fields["pipeline_id"]),
            )
            return {"spoken_extra": "CSV export is ready."}

        if key == "export_to_crm":
            result = await self._crm.push_to_crm(
                tenant_id=tenant.id,
                pipeline_run_id=int(fields["pipeline_id"]),
            )
            return {
                "spoken_extra": f"CRM export finished: {result}."
            }

        if key == "get_pipeline_cost":
            cost = await self._pipelines.get_cost(
                int(fields["pipeline_id"]), tenant.id
            )
            return {
                "spoken_extra": f"Cost summary: {cost}."
            }

        if key == "check_quota_status":
            quota = await self._tenant.get_quota(tenant.id)
            return {
                "spoken_extra": (
                    f"You've used {quota['runs_today']} of "
                    f"{quota['daily_limit']} runs today; "
                    f"{quota['concurrent_active']} concurrent active."
                )
            }

        if key == "list_command_history":
            rows = await self._commands.list_by_tenant(tenant.id, limit=5)
            if not rows:
                return {"spoken_extra": "No prior Compass commands."}
            bits = [
                f"{r.matched_capability or 'unrecognized'} ({r.status})"
                for r in rows
            ]
            return {"spoken_extra": "Recent commands: " + "; ".join(bits)}

        if key == "list_capabilities":
            return {"spoken_extra": self._registry.describe_for_speech()}

        if key == "get_all_progress":
            progress = await self._voice.get_progress(tenant.id)
            if not progress.pipelines:
                return {
                    "spoken_extra": "There's no pipeline activity yet.",
                    "suppress_ack": True,
                }

            stage_order = {a.value: i for i, a in enumerate(AGENT_NAMES)}
            # A pipeline can finish (real work done) well before Compass has
            # spoken through all of its narration — each line is its own
            # ElevenLabs call, ~1-2s, so narration trails the raw DB status
            # by up to 15-20s. "What's the progress" means what the user has
            # actually heard so far, so a still-narrating pipeline counts as
            # active even once PipelineRun.status already says completed.
            narrating_ids = await self._commands.find_actively_narrating_pipeline_ids(
                tenant.id
            )
            active = [
                p
                for p in progress.pipelines
                if str(p.status) not in ("completed", "failed", "cancelled")
                or p.id in narrating_ids
            ]

            if active:
                # "What's the progress" almost always means "what's happening
                # RIGHT NOW" — report the pipeline(s) actually still running
                # and exactly which agent has it, not a historical dump of
                # everything that's already finished.
                lines = []
                for p in active[:3]:
                    running = next(
                        (s for s in p.agent_steps if s.status == "running"), None
                    )
                    if running is None:
                        done_sorted = sorted(
                            (s for s in p.agent_steps if s.status == "done"),
                            key=lambda s: stage_order.get(s.agent_name, 99),
                        )
                        running = done_sorted[-1] if done_sorted else None
                    if running is not None:
                        lines.append(
                            f"your {_pipeline_label(p)} is currently with "
                            f"{running.persona} — {running.task_description}"
                        )
                    else:
                        lines.append(f"your {_pipeline_label(p)} is just getting started")
                extra = "; ".join(lines) + "."
                finished = len(progress.pipelines) - len(active)
                if finished:
                    extra += (
                        f" ({finished} other{'s' if finished != 1 else ''} "
                        "already finished.)"
                    )
                return {"spoken_extra": extra, "suppress_ack": True}

            bits = []
            for p in progress.pipelines[:5]:
                done = sum(1 for s in p.agent_steps if s.status == "done")
                bits.append(f"{_pipeline_label(p)} — {p.status}, {done}/{len(p.agent_steps)} agents done")
            return {
                "spoken_extra": (
                    f"Everything's wrapped up — across {len(progress.pipelines)} pipelines: "
                    + "; ".join(bits)
                    + "."
                ),
                "suppress_ack": True,
            }

        if key == "send_outreach":
            pipeline_id = fields.get("pipeline_id")
            if pipeline_id is None:
                return {
                    "spoken_extra": "I don't have a pipeline to send outreach for yet.",
                    "suppress_ack": True,
                }

            from config.constants import FlagColor, OutreachStatus

            lead_repo = LeadRepository()
            sendable: list[dict[str, Any]] = []
            already_sent = 0
            no_email = 0
            for flag in (FlagColor.GREEN, FlagColor.YELLOW):
                leads = await lead_repo.list_by_pipeline(int(pipeline_id), flag=flag)
                for lead in leads:
                    if lead.outreach_status == OutreachStatus.SENT:
                        already_sent += 1
                    elif lead.outreach_status == OutreachStatus.SKIPPED_NO_EMAIL:
                        no_email += 1
                    if (
                        lead.outreach_status == OutreachStatus.DRAFTED
                        and lead.sequence
                        and lead.contact_email
                    ):
                        sendable.append(
                            {
                                "lead_id": lead.id,
                                "company_name": lead.company_name,
                                "flag": str(lead.flag),
                            }
                        )

            if not sendable:
                # Be specific about WHY, honestly reflecting real state rather
                # than a flat "nothing to send" for every possible reason.
                if already_sent and not no_email:
                    detail = f"outreach was already sent to all {already_sent} of them"
                elif already_sent and no_email:
                    detail = (
                        f"{already_sent} already got outreach sent, and the rest "
                        f"have no email on file to send to"
                    )
                elif no_email:
                    detail = "none of them have a contact email on file to send to"
                else:
                    detail = "nothing's drafted and ready to send yet"
                return {
                    "pipeline_run_id": pipeline_id,
                    "spoken_extra": f"There's nothing left to send for that pipeline — {detail}.",
                    "suppress_ack": True,
                }

            # Reuse the same real language understanding used to resolve the
            # proactive send-confirmation ask, so a direct command like "send
            # it to Acme but not Beta" works here too, not just as an answer
            # to a question Compass asked first.
            decision = await self._voice.resolve_outreach_selection(
                str(intent.get("transcript") or ""), sendable
            )
            if decision.decline:
                return {
                    "pipeline_run_id": pipeline_id,
                    "spoken_extra": "Understood — I won't send anything.",
                    "suppress_ack": True,
                }
            lead_ids: list[int] | None = None
            if not decision.send_all and decision.applicable and decision.send_lead_ids:
                lead_ids = decision.send_lead_ids
            # A direct "send it" command with nothing specific enough to
            # narrow down to (applicable=False or no ids resolved) still
            # means send — unlike the confirmation-reply case, there's no
            # open question to leave hanging here, so default to all.

            from services.agents.send_outreach_service import build_outreach_send_service

            sender = build_outreach_send_service()
            result = await sender.send_touch_one(
                pipeline_run_id=int(pipeline_id), lead_ids=lead_ids
            )

            plural = "s" if result.sent != 1 else ""
            spoken = f"Sent {result.sent} outreach email{plural}."
            if result.skipped_no_email:
                spoken += f" {result.skipped_no_email} had no email on file."
            if result.failed:
                spoken += f" {result.failed} failed to send."
            if lead_ids is not None:
                left = len(sendable) - len(lead_ids)
                if left > 0:
                    left_plural = "s" if left != 1 else ""
                    spoken += f" Left {left} lead{left_plural} as drafts for later."
            return {"pipeline_run_id": pipeline_id, "spoken_extra": spoken}

        raise ValueError(f"No dispatcher wired for capability {key}")

    def _fallback_reply(self) -> str:
        """
        LLM-outage-only fallback. Compass's real replies are always the
        router LLM's own transcript-aware ``suggested_reply`` — this fires
        only when that call itself failed to return one, so it stays honest
        about not having understood rather than pretending otherwise with a
        scripted line.
        """
        return "Sir, I couldn't process that just now — could you try again?"

    async def _follow_pipeline(
        self, command_id: int, pipeline_run_id: int
    ) -> None:
        """Subscribe to SSE progress and emit narration events (+ TTS ids)."""
        from helpers import publish, subscribe

        seen: set[tuple[str, str]] = set()
        terminal_status = CompassCommandStatus.COMPLETED

        async def emit_from_payload(payload: dict[str, Any]) -> None:
            nonlocal terminal_status
            if payload.get("event") == "narration" or payload.get(
                "type"
            ) == "narration":
                return
            agent = str(payload.get("agent") or "")
            status = str(payload.get("status") or "")
            key = (agent, status)
            if not agent or not status or key in seen:
                return
            line = narration_line(payload)
            if not line:
                if agent == "pipeline" and status in _TERMINAL_PIPELINE:
                    seen.add(key)
                    if status in {"failed", PipelineRunStatus.FAILED.value}:
                        terminal_status = CompassCommandStatus.FAILED
                return
            seen.add(key)
            await self._publish_narration(
                pipeline_run_id,
                line,
                payload,
                command_log_id=command_id,
            )
            if agent == "pipeline" and status in _TERMINAL_PIPELINE:
                if status in {"failed", PipelineRunStatus.FAILED.value}:
                    terminal_status = CompassCommandStatus.FAILED

        try:
            # Live subscribe (async workers). Race: eager Celery may finish
            # before we attach — replay from AgentStepLog afterwards.
            listen = asyncio.create_task(
                self._listen_sse(pipeline_run_id, emit_from_payload)
            )
            await asyncio.sleep(0.05)

            run = await self._pipeline_repo.get_by_id(pipeline_run_id)
            if run is not None and str(run.status) in _TERMINAL_PIPELINE:
                await self._replay_from_steps(pipeline_run_id, emit_from_payload)
                if str(run.status) in {
                    PipelineRunStatus.FAILED.value,
                    "failed",
                }:
                    terminal_status = CompassCommandStatus.FAILED
                listen.cancel()
                try:
                    await listen
                except asyncio.CancelledError:
                    pass
            else:
                await listen

            if terminal_status == CompassCommandStatus.COMPLETED:
                asked = await self._maybe_ask_send_confirmation(
                    command_id, pipeline_run_id
                )
                if asked:
                    return

            await self._commands.update_status(command_id, terminal_status)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Compass narration failed for pipeline %s", pipeline_run_id
            )
            try:
                await self._commands.update_status(
                    command_id, CompassCommandStatus.FAILED
                )
            except Exception:  # noqa: BLE001
                pass

    async def _maybe_ask_send_confirmation(
        self, command_id: int, pipeline_run_id: int
    ) -> bool:
        """
        After a successful run, if there are drafted-but-unsent leads with a
        real contact email, ask (real TTS, real count) whether to send the
        follow-up and leave the command AWAITING_CONFIRMATION. Returns True
        if a confirmation question was asked (caller should not mark COMPLETED).
        """
        from config.constants import FlagColor, OutreachStatus

        lead_repo = LeadRepository()
        sendable: list[dict[str, Any]] = []
        for flag in (FlagColor.GREEN, FlagColor.YELLOW):
            leads = await lead_repo.list_by_pipeline(pipeline_run_id, flag=flag)
            for lead in leads:
                if (
                    lead.outreach_status == OutreachStatus.DRAFTED
                    and lead.sequence
                    and lead.contact_email
                ):
                    sendable.append(
                        {
                            "lead_id": lead.id,
                            "company_name": lead.company_name,
                            "flag": str(lead.flag),
                        }
                    )

        if not sendable:
            return False

        names = ", ".join(f"{l['company_name']} ({l['flag']})" for l in sendable)
        plural = "s" if len(sendable) != 1 else ""
        question = (
            f"{len(sendable)} lead{plural} ready with drafted outreach: {names}. "
            "Should I send to all of them, just some, or none?"
        )
        await self._publish_narration(
            pipeline_run_id,
            question,
            {"agent": "orchestrator", "status": "awaiting_confirmation"},
            command_log_id=command_id,
        )
        await self._commands.update_status(
            command_id, CompassCommandStatus.AWAITING_CONFIRMATION
        )
        await self._commands.set_pending_action(
            command_id,
            {
                "action": "send_outreach_emails",
                "pipeline_run_id": pipeline_run_id,
                "leads": sendable,
            },
        )
        return True

    async def _listen_sse(
        self,
        pipeline_run_id: int,
        emit_from_payload,
    ) -> None:
        from helpers import subscribe

        async for frame in subscribe(pipeline_run_id, poll_timeout=0.25):
            raw = frame.removeprefix("data: ").strip()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            await emit_from_payload(payload)
            if (
                payload.get("agent") == "pipeline"
                and str(payload.get("status")) in _TERMINAL_PIPELINE
            ):
                break

    async def _replay_from_steps(
        self, pipeline_run_id: int, emit_from_payload
    ) -> None:
        steps = await self._steps.list_by_pipeline(pipeline_run_id)
        order = {a.value: i for i, a in enumerate(AGENT_NAMES)}
        steps_sorted = sorted(
            steps, key=lambda s: order.get(s.agent_name, 99)
        )
        for step in steps_sorted:
            status = str(step.status)
            if status == "done":
                # Emit running then done for natural narration order.
                await emit_from_payload(
                    {
                        "agent": step.agent_name,
                        "status": "running",
                        "pipeline_run_id": pipeline_run_id,
                    }
                )
                count = None
                if isinstance(step.output, dict):
                    count = step.output.get("count")
                payload: dict[str, Any] = {
                    "agent": step.agent_name,
                    "status": "done",
                    "pipeline_run_id": pipeline_run_id,
                }
                if count is not None:
                    payload["count"] = count
                # Enrich qualification greens from leads when available.
                if step.agent_name == AgentName.QUALIFICATION.value:
                    leads = await LeadRepository().list_by_pipeline(
                        pipeline_run_id
                    )
                    payload["count"] = len(leads)
                    payload["green_count"] = sum(
                        1 for lead in leads if str(lead.flag) == "green"
                    )
                await emit_from_payload(payload)
            elif status == "failed":
                await emit_from_payload(
                    {
                        "agent": step.agent_name,
                        "status": "failed",
                        "pipeline_run_id": pipeline_run_id,
                    }
                )

        run = await self._pipeline_repo.get_by_id(pipeline_run_id)
        leads = await LeadRepository().list_by_pipeline(pipeline_run_id)
        await emit_from_payload(
            {
                "agent": "pipeline",
                "status": str(run.status) if run else "completed",
                "final_count": len(leads),
                "pipeline_run_id": pipeline_run_id,
            }
        )

    async def _publish_narration(
        self,
        pipeline_run_id: int,
        text: str,
        source: dict[str, Any],
        *,
        command_log_id: int | None = None,
    ) -> None:
        from exceptions.custom_exception import ExternalServiceError
        from helpers import publish

        event: dict[str, Any] = {
            "event": "narration",
            "type": "narration",
            "agent": "orchestrator",
            "persona": get_persona("orchestrator"),
            "status": "spoken",
            "text": text,
            "source_agent": source.get("agent"),
            "source_status": source.get("status"),
            "pipeline_run_id": pipeline_run_id,
            "audio_available": False,
        }
        if command_log_id is not None:
            event["command_log_id"] = command_log_id

        # TTS failures must never kill the SSE narration stream — text-only fallback.
        try:
            audio = await self._tts.synthesize(text)
            if command_log_id is not None:
                # Unique per narration line — a pipeline run emits many lines
                # under the SAME command_log_id, and reusing that bare id as
                # the cache key would make each new line overwrite the last.
                audio_id = f"{command_log_id}:{uuid4().hex[:8]}"
                self._tts.store_audio(audio_id, audio, text=text)
                event["audio_id"] = audio_id
                event["audio_available"] = True
        except ExternalServiceError as exc:
            logger.warning(
                "tts unavailable; narration text-only reason=%s",
                exc.message,
            )
            event["tts_error"] = "unavailable"

        publish(pipeline_run_id, event)


def _pipeline_label(run: Any) -> str:
    """'{industry} pipeline (#id)' when a name is known, else just '#id' —
    always includes the id too, since some commands (cancel, delete, status
    checks) need a real number to act on, not just a spoken label."""
    icp = getattr(run, "icp_input", None) or {}
    industry = str(icp.get("industry") or "").strip()
    if industry:
        return f"{industry} pipeline (#{run.id})"
    return f"pipeline #{run.id}"


def narration_line(payload: dict[str, Any]) -> str | None:
    """Map agent status events → Compass spoken narration (personas from Step 22)."""
    agent = str(payload.get("agent") or "")
    status = str(payload.get("status") or "")
    persona = get_persona(agent) if agent not in {"pipeline", ""} else "Compass"
    count = payload.get("count")
    green = payload.get("green_count")
    final_count = payload.get("final_count", count)

    if status == "failed" and agent not in {"pipeline", ""}:
        return (
            f"{persona} ran into an issue and I've logged it — the rest of "
            "the pipeline is continuing with what we have so far."
        )

    if agent == AgentName.DISCOVERY.value and status == "running":
        return "Handing this over to Scout to find matching companies."
    if agent == AgentName.DISCOVERY.value and status == "done":
        n = count if count is not None else 0
        return (
            f"Scout found {n} companies. Passing to Atlas for enrichment."
        )
    if agent == AgentName.ENRICHMENT.value and status == "running":
        return "Atlas is enriching those companies now."
    if agent == AgentName.ENRICHMENT.value and status == "done":
        return "Atlas finished enrichment. Passing to Relay to find contact emails."
    if agent == AgentName.RELAY.value and status == "running":
        return "Relay is visiting each site to find a real contact email."
    if agent == AgentName.RELAY.value and status == "done":
        n = count if count is not None else 0
        return (
            f"Relay found contact emails for {n} companies. "
            "Handing off to Sage for scoring."
        )
    if agent == AgentName.QUALIFICATION.value and status == "running":
        return "Sage is scoring fit against your ICP."
    if agent == AgentName.QUALIFICATION.value and status == "done":
        n = count if count is not None else 0
        g = green if green is not None else 0
        return (
            f"Sage scored {n} leads, {g} came back green. "
            "Muse is writing openers now."
        )
    if agent == AgentName.PERSONALIZATION.value and status == "running":
        return "Muse is writing personalized openers."
    if agent == AgentName.PERSONALIZATION.value and status == "done":
        return (
            "Muse finished the personalized openers. "
            "Echo is drafting the outreach sequences."
        )
    if agent == AgentName.OUTREACH.value and status == "running":
        return "Echo is drafting the outreach sequences."
    if agent == AgentName.OUTREACH.value and status == "done":
        # Not the final tally — the authoritative lead count isn't settled
        # until the pipeline itself reports "completed" just after this, and
        # narrating a count here too has previously shown a stale/zero read
        # racing the real one. Say only what's actually true at this point.
        return "Echo has completed the sequences."
    if agent == "pipeline" and status == "completed":
        n = final_count if final_count is not None else 0
        return (
            f"Echo has completed the sequences. The full run is done — "
            f"{n} qualified leads are ready."
        )
    if agent == "pipeline" and status == "failed":
        return (
            "Sir, the run failed — I've logged the reason. "
            "Partial results may still be available."
        )
    if agent == "pipeline" and status == "cancelled":
        return "Sir, the pipeline has been cancelled as requested."
    return None


def _utcnow_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
