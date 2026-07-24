"""
Replays already-completed pipeline steps as narration SSE frames.

Pipelines routinely finish in 1-2 seconds — well before a client's SSE
connection round-trip completes — so pure live Redis pub/sub (helpers.sse_helper.subscribe)
yields nothing for runs that are already terminal by the time anyone
subscribes. This mirrors the replay fallback CompassAgent already uses
internally for voice narration, but exposes it to any SSE consumer
(the frontend included) so completed runs are never silent.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from config.constants import AGENT_NAMES, AgentName, PipelineRunStatus, get_persona
from helpers.sse_helper import format_sse, subscribe  # noqa: E402 — loaded via helpers._load() before this module
from repositories import AgentStepLogRepository, LeadRepository, PipelineRunRepository

# Exported so callers (e.g. the /pipelines/{id}/stream route) can decide
# whether a run is already terminal without duplicating this set.
TERMINAL_PIPELINE_STATUSES = frozenset(
    {
        PipelineRunStatus.COMPLETED.value,
        PipelineRunStatus.FAILED.value,
        PipelineRunStatus.CANCELLED.value,
        "completed",
        "failed",
        "cancelled",
    }
)


def replay_audio_key(pipeline_run_id: int, index: int) -> str:
    """TTS cache key for a replayed narration line — not a CompassCommandLog id."""
    return f"replay:{pipeline_run_id}:{index}"


def narration_line(payload: dict[str, Any]) -> str | None:
    """Map agent status events -> Compass spoken narration. Mirrors CompassAgent."""
    agent = str(payload.get("agent") or "")
    status = str(payload.get("status") or "")
    count = payload.get("count")
    green = payload.get("green_count")
    final_count = payload.get("final_count", count)

    if status == "failed" and agent not in {"pipeline", ""}:
        persona = get_persona(agent)
        return (
            f"{persona} ran into an issue and I've logged it — the rest of "
            "the pipeline is continuing with what we have so far."
        )

    if agent == AgentName.DISCOVERY.value and status == "running":
        return "Handing this over to Scout to find matching companies."
    if agent == AgentName.DISCOVERY.value and status == "done":
        n = count if count is not None else 0
        return f"Scout found {n} companies. Passing to Atlas for enrichment."
    if agent == AgentName.ENRICHMENT.value and status == "running":
        return "Atlas is enriching those companies now."
    if agent == AgentName.ENRICHMENT.value and status == "done":
        return "Atlas finished enrichment. Passing to Relay to find contact emails."
    if agent == AgentName.RELAY.value and status == "running":
        return "Relay is visiting each site to find a real contact email."
    if agent == AgentName.RELAY.value and status == "done":
        n = count if count is not None else 0
        return f"Relay found contact emails for {n} companies. Handing off to Sage for scoring."
    if agent == AgentName.QUALIFICATION.value and status == "running":
        return "Sage is scoring fit against your ICP."
    if agent == AgentName.QUALIFICATION.value and status == "done":
        n = count if count is not None else 0
        g = green if green is not None else 0
        return f"Sage scored {n} leads, {g} came back green. Muse is writing openers now."
    if agent == AgentName.PERSONALIZATION.value and status == "running":
        return "Muse is writing personalized openers."
    if agent == AgentName.PERSONALIZATION.value and status == "done":
        return "Muse finished the personalized openers. Echo is drafting the outreach sequences."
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
        return f"Echo has completed the sequences. The full run is done — {n} qualified leads are ready."
    if agent == "pipeline" and status == "failed":
        return "Sir, the run failed — I've logged the reason. Partial results may still be available."
    if agent == "pipeline" and status == "cancelled":
        return "Sir, the pipeline has been cancelled as requested."
    return None


async def build_replay_events(
    pipeline_run_id: int,
    *,
    step_log_repo: AgentStepLogRepository | None = None,
    lead_repo: LeadRepository | None = None,
    pipeline_repo: PipelineRunRepository | None = None,
) -> list[dict[str, Any]]:
    """Reconstructs the ordered narration event payloads for a completed run."""
    steps_repo = step_log_repo or AgentStepLogRepository()
    leads_repo = lead_repo or LeadRepository()
    runs_repo = pipeline_repo or PipelineRunRepository()

    steps = await steps_repo.list_by_pipeline(pipeline_run_id)
    order = {a.value: i for i, a in enumerate(AGENT_NAMES)}
    steps_sorted = sorted(steps, key=lambda s: order.get(s.agent_name, 99))

    events: list[dict[str, Any]] = []
    for step in steps_sorted:
        status = str(step.status)
        if status == "done":
            events.append(
                {"agent": step.agent_name, "status": "running", "pipeline_run_id": pipeline_run_id}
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
            if step.agent_name == AgentName.QUALIFICATION.value:
                leads = await leads_repo.list_by_pipeline(pipeline_run_id)
                payload["count"] = len(leads)
                payload["green_count"] = sum(1 for lead in leads if str(lead.flag) == "green")
            events.append(payload)
        elif status == "failed":
            events.append(
                {"agent": step.agent_name, "status": "failed", "pipeline_run_id": pipeline_run_id}
            )

    run = await runs_repo.get_by_id(pipeline_run_id)
    leads = await leads_repo.list_by_pipeline(pipeline_run_id)
    events.append(
        {
            "agent": "pipeline",
            "status": str(run.status) if run else "completed",
            "final_count": len(leads),
            "pipeline_run_id": pipeline_run_id,
        }
    )
    return events


async def replay_pipeline_narration(
    pipeline_run_id: int,
    *,
    tts_service: Any | None = None,
) -> AsyncIterator[str]:
    """
    Yields SSE narration frames for an already-terminal pipeline run,
    synthesizing fresh TTS audio per line when a TtsService is provided.

    Frame shape matches the live CompassAgent narration event so frontend
    consumers don't need to branch on replay-vs-live.
    """
    events = await build_replay_events(pipeline_run_id)

    seen: set[tuple[str, str]] = set()
    for payload in events:
        agent = str(payload.get("agent") or "")
        status = str(payload.get("status") or "")
        key = (agent, status)
        if not agent or not status or key in seen:
            continue

        line = narration_line(payload)
        if not line:
            continue
        seen.add(key)

        event: dict[str, Any] = {
            "event": "narration",
            "type": "narration",
            "agent": "orchestrator",
            "persona": get_persona("orchestrator"),
            "status": "spoken",
            "text": line,
            "source_agent": payload.get("agent"),
            "source_status": payload.get("status"),
            "pipeline_run_id": pipeline_run_id,
            "audio_available": False,
            "replay": True,
        }

        if tts_service is not None:
            from exceptions.custom_exception import ExternalServiceError

            try:
                audio = await tts_service.synthesize(line)
                replay_key = replay_audio_key(pipeline_run_id, len(seen))
                tts_service.store_audio(replay_key, audio, text=line)
                event["replay_audio_index"] = len(seen)
                event["audio_available"] = True
            except ExternalServiceError:
                pass

        yield format_sse(event)


async def stream_pipeline_events(
    pipeline_run_id: int,
    *,
    is_terminal: bool,
    tts_service: Any | None = None,
    pipeline_repo: PipelineRunRepository | None = None,
    grace_seconds: float = 1.5,
    max_stream_seconds: float = 120.0,
) -> AsyncIterator[str]:
    """
    Merged live/replay SSE source for a single pipeline stream connection.

    If the run was already terminal when the client connected, replay
    immediately. Otherwise subscribe live — but pipelines can finish in the
    gap between the terminal-status check and the subscribe() attaching, so
    if live yields nothing at all within `grace_seconds` we re-check status
    and fall back to replay rather than leaving the client silent.

    Only the *first* wait is bounded — narration lines are ~1-2s apart
    (each is a real ElevenLabs TTS call), so repeatedly wrapping the same
    live generator's __anext__() in asyncio.wait_for would cancel it
    mid-poll on every gap and silently kill the Redis pubsub subscription.
    """
    if is_terminal:
        async for frame in replay_pipeline_narration(pipeline_run_id, tts_service=tts_service):
            yield frame
        return

    # auto_close_statuses=frozenset(): the raw pipeline-worker "completed" event
    # fires the moment the Celery task finishes, but CompassAgent's narration
    # (one ElevenLabs call per line) keeps publishing to this same channel for
    # 15-20s afterward — subscribe()'s default close-on-"completed" would cut
    # the stream off before any narration ever arrives. We close ourselves
    # once the narration wrapper itself reports done (see is_narration_terminal).
    live = subscribe(pipeline_run_id, auto_close_statuses=frozenset())
    live_iter = live.__aiter__()
    try:
        first_task = asyncio.ensure_future(live_iter.__anext__())
        try:
            first_frame = await asyncio.wait_for(asyncio.shield(first_task), timeout=grace_seconds)
        except asyncio.TimeoutError:
            runs_repo = pipeline_repo or PipelineRunRepository()
            run = await runs_repo.get_by_id(pipeline_run_id)
            if run is not None and str(run.status) in TERMINAL_PIPELINE_STATUSES:
                first_task.cancel()
                async for replay_frame in replay_pipeline_narration(
                    pipeline_run_id, tts_service=tts_service
                ):
                    yield replay_frame
                return
            # Still running — keep waiting on the same in-flight call, unbounded.
            first_frame = await first_task
        except StopAsyncIteration:
            return

        yield first_frame
        if is_narration_terminal(first_frame):
            return

        deadline = asyncio.get_event_loop().time() + max_stream_seconds
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return
            try:
                frame = await asyncio.wait_for(live_iter.__anext__(), timeout=remaining)
            except (asyncio.TimeoutError, StopAsyncIteration):
                return
            yield frame
            if is_narration_terminal(frame):
                return
    finally:
        aclose = getattr(live_iter, "aclose", None)
        if aclose is not None:
            await aclose()


def is_narration_terminal(sse_frame: str) -> bool:
    """True once the narration wrapper itself reports the run done — not the raw pipeline event."""
    raw = sse_frame.removeprefix("data:").strip()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(payload, dict):
        return False
    if payload.get("event") != "narration" and payload.get("type") != "narration":
        return False
    return str(payload.get("source_status")) in TERMINAL_PIPELINE_STATUSES
