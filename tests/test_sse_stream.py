import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from config.constants import AGENT_NAMES
from helpers.sse_helper import (
    SSE_CLIENT_NAME_PREFIX,
    count_sse_redis_clients,
    publish,
    subscribe,
)
from models import PipelineRun, Tenant, User
from repositories import AgentStepLogRepository, PipelineRunRepository
from services.agents.graph import invoke_pipeline_graph
from services.search_service import SearchResult, SearchService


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


def _signup(client: TestClient, email: str, name: str) -> str:
    from tests.conftest import latest_otp_code

    response = client.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": "password123"},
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


def _parse_sse_chunk(chunk: str) -> dict:
    line = chunk.strip()
    assert line.startswith("data: "), chunk
    return json.loads(line.removeprefix("data: ").strip())


class _StubSearchProvider:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        return [
            SearchResult(title="Acme SaaS", link="https://acme-saas.example"),
            SearchResult(title="Beta Cloud", link="https://beta-cloud.example"),
        ][:num]


def _stub_llm():
    qual_n = {"n": 0}

    async def _invoke(system: str, user: str) -> str:
        system_l = system.lower()
        if "touch_1" in system_l or "sequences" in system_l:
            return json.dumps(
                {
                    "touch_1": {
                        "day": 1,
                        "channel": "email",
                        "subject": "Hi",
                        "body": "Saw your Series A momentum.",
                    },
                    "touch_2": {
                        "day": 3,
                        "channel": "email",
                        "subject": "Re: Hi",
                        "body": "Following up on my note about Series A.",
                    },
                    "touch_3": {
                        "day": 7,
                        "channel": "email",
                        "subject": "Last ping",
                        "body": "Closing the loop on Series A.",
                    },
                }
            )
        if "opener" in system_l:
            return "Saw your Series A — how is delivery shaping up?"
        n = qual_n["n"]
        qual_n["n"] += 1
        if n % 2 == 0:
            return json.dumps(
                {
                    "industry_score": 90,
                    "size_score": 85,
                    "signal_score": 80,
                    "decision_maker_score": 75,
                    "reasoning": "Strong match",
                }
            )
        return json.dumps(
            {
                "industry_score": 20,
                "size_score": 15,
                "signal_score": 10,
                "decision_maker_score": 5,
                "reasoning": "Weak match",
            }
        )

    return _invoke


async def _seed_run(icp: dict) -> PipelineRun:
    tenant = await Tenant.create(name="SSE Co", api_key=f"sse-{time.time_ns()}")
    user = await User.create(
        tenant_id=tenant.id,
        email=f"sse-{time.time_ns()}@example.com",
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
async def test_sse_delivers_events_in_order_during_run(db):
    run = await _seed_run(
        {
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 2,
        }
    )
    collected: list[dict] = []

    async def consumer():
        agen = subscribe(run.id)
        try:
            async for chunk in agen:
                collected.append(_parse_sse_chunk(chunk))
                last = collected[-1]
                if last.get("agent") == "pipeline" and last.get("status") == "completed":
                    break
        finally:
            await agen.aclose()

    async def producer():
        # Wait until the SSE consumer's Redis pub/sub client is live.
        deadline = time.time() + 5
        while time.time() < deadline:
            if count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run.id}:") >= 1:
                break
            await asyncio.sleep(0.05)
        await invoke_pipeline_graph(
            pipeline_run_id=run.id,
            tenant_id=run.tenant_id,
            icp=run.icp_input,
            step_log_repo=AgentStepLogRepository(),
            pipeline_repo=PipelineRunRepository(),
            search_service=SearchService(_StubSearchProvider()),
            llm_invoke=_stub_llm(),
        )

    await asyncio.wait_for(asyncio.gather(consumer(), producer()), timeout=45)

    assert collected, "expected SSE events during pipeline run"
    # Real-time order: early discovery before terminal completion.
    agents_in_order = [e.get("agent") for e in collected]
    assert "discovery" in agents_in_order
    assert agents_in_order.index("discovery") < len(agents_in_order) - 1
    assert collected[-1]["status"] == "completed"
    assert collected[-1]["agent"] == "pipeline"

    # Steps progress roughly in pipeline order when status=running appears.
    running_agents = [
        e["agent"] for e in collected if e.get("status") == "running" and e.get("agent") != "pipeline"
    ]
    expected_prefix = ["discovery", "enrichment", "qualification"]
    for agent in expected_prefix:
        assert agent in running_agents
    assert running_agents.index("discovery") < running_agents.index("enrichment")
    assert running_agents.index("enrichment") < running_agents.index("qualification")


@pytest.mark.asyncio
async def test_client_disconnect_cleans_up_redis_subscription(db):
    run_id = 424242
    before = count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_id}:")
    marker = f"{SSE_CLIENT_NAME_PREFIX}:{run_id}:"

    async def _hold_stream():
        async for _chunk in subscribe(run_id, poll_timeout=0.2):
            # Never reaches a published message; cancelled mid-stream instead.
            break

    hold_task = asyncio.create_task(_hold_stream())
    deadline = time.time() + 5
    during = before
    while time.time() < deadline:
        during = count_sse_redis_clients(marker)
        if during > before:
            break
        await asyncio.sleep(0.05)

    assert during > before, "expected named Redis pub/sub client while streaming"

    # Mid-stream disconnect (same cleanup path as StreamingResponse cancel).
    hold_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hold_task

    deadline = time.time() + 5
    after = during
    while time.time() < deadline:
        after = count_sse_redis_clients(marker)
        if after <= before:
            break
        await asyncio.sleep(0.05)

    assert after <= before, (
        f"Redis subscription leaked: before={before} during={during} after={after}"
    )


@pytest.mark.asyncio
async def test_stream_auto_closes_on_completion(db):
    run_id = 515151
    frames: list[str] = []

    async def consumer():
        async for chunk in subscribe(run_id, poll_timeout=0.2):
            frames.append(chunk)

    task = asyncio.create_task(consumer())
    deadline = time.time() + 5
    while time.time() < deadline:
        if count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_id}:") >= 1:
            break
        await asyncio.sleep(0.05)

    publish(run_id, {"agent": "discovery", "status": "running", "pipeline_run_id": run_id})
    publish(run_id, {"agent": "pipeline", "status": "completed", "pipeline_run_id": run_id})

    await asyncio.wait_for(task, timeout=5)
    assert len(frames) == 2
    assert _parse_sse_chunk(frames[-1])["status"] == "completed"
    # Subscription cleaned up after auto-close.
    assert count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_id}:") == 0


@pytest.mark.asyncio
async def test_two_tenants_only_see_their_own_events(db):
    run_a = 61001
    run_b = 61002
    events_a: list[dict] = []
    events_b: list[dict] = []
    ready = asyncio.Event()

    async def consume(run_id: int, sink: list[dict]):
        async for chunk in subscribe(run_id, poll_timeout=0.2):
            sink.append(_parse_sse_chunk(chunk))
            if sink[-1].get("status") in {"completed", "failed"}:
                break

    async def wait_both_subscribed():
        deadline = time.time() + 5
        while time.time() < deadline:
            a_ok = count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_a}:") >= 1
            b_ok = count_sse_redis_clients(f"{SSE_CLIENT_NAME_PREFIX}:{run_b}:") >= 1
            if a_ok and b_ok:
                ready.set()
                return
            await asyncio.sleep(0.05)
        ready.set()

    consumer_a = asyncio.create_task(consume(run_a, events_a))
    consumer_b = asyncio.create_task(consume(run_b, events_b))
    waiter = asyncio.create_task(wait_both_subscribed())
    await asyncio.wait_for(ready.wait(), timeout=5)

    publish(run_a, {"agent": "discovery", "status": "running", "tenant": "A", "pipeline_run_id": run_a})
    publish(run_b, {"agent": "enrichment", "status": "running", "tenant": "B", "pipeline_run_id": run_b})
    publish(run_a, {"agent": "pipeline", "status": "completed", "tenant": "A", "pipeline_run_id": run_a})
    publish(run_b, {"agent": "pipeline", "status": "failed", "tenant": "B", "pipeline_run_id": run_b})

    await asyncio.wait_for(asyncio.gather(consumer_a, consumer_b, waiter), timeout=10)

    assert all(e.get("tenant") == "A" for e in events_a)
    assert all(e.get("pipeline_run_id") == run_a for e in events_a)
    assert all(e.get("tenant") == "B" for e in events_b)
    assert all(e.get("pipeline_run_id") == run_b for e in events_b)
    assert {e["status"] for e in events_a} >= {"running", "completed"}
    assert {e["status"] for e in events_b} >= {"running", "failed"}


def test_stream_route_requires_tenant_and_isolates(client, db):
    token_a = _signup(client, f"sse-a-{time.time_ns()}@example.com", "SSE Tenant A")
    token_b = _signup(client, f"sse-b-{time.time_ns()}@example.com", "SSE Tenant B")

    created = client.post(
        "/pipelines",
        headers=_auth(token_a),
        json={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai"],
            "target_count": 1,
            "force_empty_candidates": True,
        },
    )
    assert created.status_code == 201, created.text
    pipeline_id = created.json()["id"]

    # Other tenant cannot open the stream.
    forbidden = client.get(
        f"/pipelines/{pipeline_id}/stream",
        headers=_auth(token_b),
    )
    assert forbidden.status_code == 404

    # Owner can open stream; publish a completed event and ensure auto-close.
    def _publish_soon():
        time.sleep(0.3)
        publish(
            pipeline_id,
            {
                "agent": "pipeline",
                "status": "completed",
                "pipeline_run_id": pipeline_id,
            },
        )

    thread = threading.Thread(target=_publish_soon, daemon=True)
    thread.start()
    with client.stream(
        "GET",
        f"/pipelines/{pipeline_id}/stream",
        headers=_auth(token_a),
    ) as response:
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]
        bodies: list[dict] = []
        for line in response.iter_lines():
            if not line:
                continue
            if line.startswith("data: "):
                bodies.append(json.loads(line.removeprefix("data: ").strip()))
                if bodies[-1].get("source_status") == "completed":
                    break
        assert bodies
        assert bodies[-1]["source_status"] == "completed"
    thread.join(timeout=5)
