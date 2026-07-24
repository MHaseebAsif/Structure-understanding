import json
import threading
import time

import pytest
import redis

from config.constants import AGENT_NAMES, YELLOW_THRESHOLD
from config.settings import get_settings
from helpers.sse_helper import pipeline_channel
from models import AgentStepLog, PipelineRun, Tenant, User
from repositories import AgentStepLogRepository, PipelineRunRepository
from services.agents.graph import invoke_pipeline_graph, route_after_qualification
from services.search_service import SearchResult, SearchService


class _StubSearchProvider:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        return [
            SearchResult(title="Acme SaaS", link="https://acme-saas.example"),
            SearchResult(title="Beta Cloud", link="https://beta-cloud.example"),
            SearchResult(title="Gamma AI", link="https://gamma-ai.example"),
        ][:num]


def _stub_search() -> SearchService:
    return SearchService(_StubSearchProvider())


def _stub_llm_invoke():
    """Qualification / opener / outreach responses for full graph runs."""
    qual_calls = {"n": 0}

    async def _invoke(system: str, user: str) -> str:
        system_l = system.lower()
        if "touch_1" in system_l or "3-touch" in system_l or "sequences" in system_l:
            company = "your team"
            for token in ("Acme", "Beta", "Gamma", "Nova", "Harbor"):
                if token.lower() in user.lower():
                    company = token
                    break
            hook = "Series A momentum" if "acme" in user.lower() else "product push"
            return json.dumps(
                {
                    "touch_1": {
                        "day": 1,
                        "channel": "email",
                        "subject": f"Quick thought for {company}",
                        "body": (
                            f"Noticed {company}'s {hook}. "
                            "Curious whether hiring or tooling is the bottleneck."
                        ),
                    },
                    "touch_2": {
                        "day": 3,
                        "channel": "email",
                        "subject": f"Re: Quick thought for {company}",
                        "body": (
                            f"Following up on my note about {hook} at {company} — "
                            "teams in a similar spot usually share one constraint first."
                        ),
                    },
                    "touch_3": {
                        "day": 7,
                        "channel": "email",
                        "subject": f"Closing the loop — {company}",
                        "body": (
                            f"Last note from me on {hook}. "
                            "Happy to reconnect later if timing is better."
                        ),
                    },
                }
            )

        if "opener" in system_l:
            if "Acme" in user or "acme" in user.lower():
                return "Saw Acme's Series A — how is AI delivery shaping up?"
            return "Noticed your product push — open to a quick stack compare?"

        n = qual_calls["n"]
        qual_calls["n"] += 1
        if n % 2 == 0:
            return json.dumps(
                {
                    "industry_score": 90,
                    "size_score": 85,
                    "signal_score": 80,
                    "decision_maker_score": 75,
                    "reasoning": "Strong ICP match for graph routing test",
                }
            )
        return json.dumps(
            {
                "industry_score": 20,
                "size_score": 15,
                "signal_score": 10,
                "decision_maker_score": 5,
                "reasoning": "Weak ICP match for graph routing test",
            }
        )

    return _invoke


async def _seed_run(icp: dict) -> PipelineRun:
    tenant = await Tenant.create(name="Graph Co", api_key=f"graph-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"graph-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input=icp,
        status="pending",
    )
    step_repo = AgentStepLogRepository()
    await step_repo.bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )
    return run


@pytest.mark.asyncio
async def test_full_graph_run_completes_steps_in_order(db):
    run = await _seed_run(
        {
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 3,
        }
    )
    step_repo = AgentStepLogRepository()
    pipeline_repo = PipelineRunRepository()

    result = await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=run.tenant_id,
        icp=run.icp_input,
        step_log_repo=step_repo,
        pipeline_repo=pipeline_repo,
        search_service=_stub_search(),
        llm_invoke=_stub_llm_invoke(),
    )

    steps = await AgentStepLog.filter(pipeline_run_id=run.id).order_by("id")
    assert [s.agent_name for s in steps] == [a.value for a in AGENT_NAMES]
    assert all(s.status == "done" for s in steps)
    started = [s.started_at for s in steps if s.started_at is not None]
    assert started == sorted(started)

    await run.refresh_from_db()
    assert run.status == "completed"
    assert run.completed_at is not None
    assert len(result["final_leads"]) == 3
    low = [lead for lead in result["final_leads"] if lead["fit_score"] < YELLOW_THRESHOLD]
    high = [lead for lead in result["final_leads"] if lead["fit_score"] >= YELLOW_THRESHOLD]
    assert low
    assert all("opener_line" not in lead for lead in low)
    assert high
    assert all("opener_line" in lead for lead in high)


@pytest.mark.asyncio
async def test_redis_pubsub_receives_transition_messages(db):
    run = await _seed_run(
        {
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 2,
        }
    )
    channel = pipeline_channel(run.id)
    messages: list[dict] = []
    ready = threading.Event()

    def _subscribe():
        client = redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)
        pubsub = client.pubsub()
        pubsub.subscribe(channel)
        ready.set()
        deadline = time.time() + 15
        while time.time() < deadline:
            msg = pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg and msg.get("type") == "message":
                messages.append(json.loads(msg["data"]))
                if any(m.get("status") == "completed" for m in messages):
                    break
        pubsub.unsubscribe(channel)
        pubsub.close()
        client.close()

    thread = threading.Thread(target=_subscribe, daemon=True)
    thread.start()
    assert ready.wait(timeout=5)

    await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=run.tenant_id,
        icp=run.icp_input,
        step_log_repo=AgentStepLogRepository(),
        pipeline_repo=PipelineRunRepository(),
        search_service=_stub_search(),
        llm_invoke=_stub_llm_invoke(),
    )
    thread.join(timeout=20)

    assert messages, "expected redis pub/sub messages"
    agents = {m.get("agent") for m in messages if m.get("status") == "running"}
    assert "discovery" in agents
    assert "qualification" in agents
    assert any(m.get("status") == "completed" for m in messages)


@pytest.mark.asyncio
async def test_empty_candidates_conditional_routing_does_not_crash(db):
    run = await _seed_run(
        {
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": [],
            "target_count": 1,
            "force_empty_candidates": True,
        }
    )

    assert route_after_qualification({"qualified": []}) == "finalize"

    result = await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=run.tenant_id,
        icp=run.icp_input,
        step_log_repo=AgentStepLogRepository(),
        pipeline_repo=PipelineRunRepository(),
        search_service=_stub_search(),
        llm_invoke=_stub_llm_invoke(),
    )

    steps = await AgentStepLog.filter(pipeline_run_id=run.id)
    assert all(s.status == "done" for s in steps)
    assert result["candidates"] == []
    assert result["final_leads"] == []
    await run.refresh_from_db()
    assert run.status == "completed"


@pytest.mark.asyncio
async def test_pipeline_status_completed_after_graph(db):
    run = await _seed_run(
        {
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 1,
        }
    )
    await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=run.tenant_id,
        icp=run.icp_input,
        step_log_repo=AgentStepLogRepository(),
        pipeline_repo=PipelineRunRepository(),
        search_service=_stub_search(),
        llm_invoke=_stub_llm_invoke(),
    )
    await run.refresh_from_db()
    assert run.status == "completed"
