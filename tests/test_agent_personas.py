"""Step 22 — agent persona display layer (SSE only; DB stays canonical)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from config.constants import AGENT_NAMES, AGENT_PERSONAS, get_persona
from helpers import progress_event, publish, subscribe, with_persona
from models import AgentStepLog, PipelineRun, Tenant, User
from repositories import AgentStepLogRepository


def test_get_persona_known_and_unknown():
    assert get_persona("discovery") == "Scout"
    assert get_persona("enrichment") == "Atlas"
    assert get_persona("qualification") == "Sage"
    assert get_persona("personalization") == "Muse"
    assert get_persona("outreach") == "Echo"
    assert get_persona("orchestrator") == "Compass"
    assert get_persona("not-a-real-agent") == "Agent"
    assert get_persona("") == "Agent"


def test_progress_event_includes_agent_and_persona():
    event = progress_event("discovery", "done", pipeline_run_id=1, count=3)
    assert event["agent"] == "discovery"
    assert event["persona"] == "Scout"
    assert event["status"] == "done"
    assert event["count"] == 3


def test_with_persona_preserves_explicit_persona():
    assert with_persona({"agent": "discovery", "persona": "Custom"})["persona"] == "Custom"


@pytest.mark.asyncio
async def test_sse_messages_include_agent_and_persona(db):
    run_id = 722001
    frames: list[dict] = []

    async def consumer():
        async for chunk in subscribe(run_id, poll_timeout=0.2):
            data = chunk.removeprefix("data: ").strip()
            frames.append(json.loads(data))
            if frames[-1].get("status") == "completed":
                break

    task = asyncio.create_task(consumer())
    deadline = time.time() + 5
    from helpers import SSE_CLIENT_NAME_PREFIX, count_sse_redis_clients

    while time.time() < deadline:
        if count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_id}:") >= 1:
            break
        await asyncio.sleep(0.05)

    publish(
        run_id,
        {"agent": "discovery", "status": "running", "pipeline_run_id": run_id},
    )
    publish(
        run_id,
        {"agent": "pipeline", "status": "completed", "pipeline_run_id": run_id},
    )

    await asyncio.wait_for(task, timeout=5)
    discovery = next(f for f in frames if f.get("agent") == "discovery")
    assert discovery["persona"] == "Scout"
    assert discovery["agent"] == "discovery"
    terminal = frames[-1]
    assert terminal["status"] == "completed"
    assert terminal["persona"] == "Agent"  # unknown key → safe fallback


@pytest.mark.asyncio
async def test_agent_step_log_stores_canonical_keys_only(db):
    tenant = await Tenant.create(
        name="Persona Tenant", api_key=f"persona-{time.time_ns()}"
    )
    user = await User.create(
        tenant_id=tenant.id,
        email=f"persona-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS"},
        status="pending",
    )
    await AgentStepLogRepository().bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )

    rows = await AgentStepLog.filter(pipeline_run_id=run.id).order_by("id")
    names = [r.agent_name for r in rows]
    assert names == [a.value for a in AGENT_NAMES]
    assert "Scout" not in names
    assert all(n not in AGENT_PERSONAS.values() for n in names)

    # No persona-shaped field on the model / row payload.
    for row in rows:
        dump = row.__dict__
        assert "persona" not in dump
        assert row.agent_name in AGENT_PERSONAS


def test_renaming_persona_updates_future_output_only(monkeypatch):
    monkeypatch.setitem(AGENT_PERSONAS, "discovery", "Test")
    assert get_persona("discovery") == "Test"
    event = progress_event("discovery", "running", pipeline_run_id=9)
    assert event["persona"] == "Test"
    assert event["agent"] == "discovery"
    # Canonical key mapping unchanged for other agents.
    assert get_persona("enrichment") == "Atlas"
