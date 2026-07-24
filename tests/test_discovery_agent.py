import time
from typing import Any

import pytest

from config.constants import AGENT_NAMES
from exceptions.custom_exception import ExternalServiceError
from models import AgentStepLog, PipelineRun, Tenant, User
from repositories import AgentStepLogRepository, PipelineRunRepository
from services.agents.discovery_agent import (
    build_query_variations,
    discover_candidates,
)
from services.agents.graph import invoke_pipeline_graph
from services.search_service import SearchResult, SearchService


class ScriptedSearchProvider:
    """Deterministic SearchProvider for unit/integration tests."""

    def __init__(self, responses: dict[str, list[SearchResult]] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[str] = []

    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        self.calls.append(query)
        # Match by substring so ICP query variations resolve to scripts.
        for key, results in self.responses.items():
            if key.lower() in query.lower():
                return results[:num]
        return []


class FailingSearchProvider:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        raise ExternalServiceError("Search API error (401): Invalid API key.")


def _yoga_provider() -> ScriptedSearchProvider:
    return ScriptedSearchProvider(
        {
            "yoga": [
                SearchResult(
                    title="Yoga Yoga Austin",
                    link="https://www.yogayoga.com/austin",
                    snippet="Austin yoga studios",
                ),
                SearchResult(
                    title="Black Swan Yoga",
                    link="https://blackswanyoga.com",
                    snippet="Hot yoga in Austin TX",
                ),
                SearchResult(
                    title="Yoga Yoga Austin",
                    link="https://yogayoga.com/schedule",
                    snippet="Duplicate domain variant",
                ),
                SearchResult(
                    title="Austin Yoga Directory",
                    link="https://www.yelp.com/biz/yoga-austin",
                    snippet="Should be skipped",
                ),
                SearchResult(
                    title="Ruta Maya Yoga",
                    link="https://rutamayayoga.com",
                    snippet="Neighborhood studio",
                ),
            ],
            "impossible-unicorn-atlantis": [],
        }
    )


async def _seed_run(icp: dict[str, Any]) -> PipelineRun:
    tenant = await Tenant.create(
        name="Discovery Co", api_key=f"disc-{time.time_ns()}"
    )
    user = await User.create(
        tenant_id=tenant.id,
        email=f"disc-{time.time_ns()}@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input=icp,
        status="pending",
    )
    await AgentStepLogRepository().bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )
    return run


def test_build_query_variations_returns_3_to_5_queries():
    queries = build_query_variations(
        {
            "industry": "yoga studios",
            "location": "Austin",
            "company_size": "1-10",
            "keywords": ["hot yoga", "vinyasa"],
        }
    )
    assert 3 <= len(queries) <= 5
    assert any("yoga studios" in q.lower() and "austin" in q.lower() for q in queries)


@pytest.mark.asyncio
async def test_narrow_icp_returns_plausible_companies(db):
    icp = {
        "industry": "yoga studios",
        "company_size": "1-10",
        "location": "Austin",
        "keywords": ["hot yoga"],
        "target_count": 5,
    }
    run = await _seed_run(icp)
    provider = _yoga_provider()
    search = SearchService(provider)

    candidates = await discover_candidates(
        icp,
        search_service=search,
        step_log_repo=AgentStepLogRepository(),
        pipeline_run_id=run.id,
    )

    assert candidates
    names = " ".join(c["company_name"].lower() for c in candidates)
    assert "yoga" in names
    domains = [c["domain"] for c in candidates]
    assert "yogayoga.com" in domains
    assert "yelp.com" not in domains
    assert provider.calls, "expected search queries to be issued"


@pytest.mark.asyncio
async def test_impossible_icp_returns_empty_list_gracefully(db):
    icp = {
        "industry": "impossible-unicorn-atlantis farms",
        "company_size": "1-10",
        "location": "Atlantis",
        "keywords": ["xyzzy"],
        "target_count": 5,
    }
    run = await _seed_run(icp)
    search = SearchService(_yoga_provider())

    candidates = await discover_candidates(
        icp,
        search_service=search,
        step_log_repo=AgentStepLogRepository(),
        pipeline_run_id=run.id,
    )
    assert candidates == []


@pytest.mark.asyncio
async def test_search_api_failure_logged_and_pipeline_continues(db):
    icp = {
        "industry": "yoga studios",
        "company_size": "1-10",
        "location": "Austin",
        "keywords": ["hot yoga"],
        "target_count": 5,
    }
    run = await _seed_run(icp)
    step_repo = AgentStepLogRepository()
    pipeline_repo = PipelineRunRepository()

    result = await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=run.tenant_id,
        icp=icp,
        step_log_repo=step_repo,
        pipeline_repo=pipeline_repo,
        search_service=SearchService(FailingSearchProvider()),
    )

    assert result["candidates"] == []
    discovery_step = await AgentStepLog.get(
        pipeline_run_id=run.id, agent_name="discovery"
    )
    assert discovery_step.error_message
    assert "Invalid API key" in discovery_step.error_message
    assert discovery_step.status == "done"

    await run.refresh_from_db()
    assert run.status == "completed"
    steps = await AgentStepLog.filter(pipeline_run_id=run.id)
    assert all(s.status == "done" for s in steps)


@pytest.mark.asyncio
async def test_duplicate_domains_across_query_variations_are_deduped(db):
    icp = {
        "industry": "yoga studios",
        "company_size": "1-10",
        "location": "Austin",
        "keywords": ["hot yoga", "vinyasa"],
        "target_count": 10,
    }
    run = await _seed_run(icp)
    # Same domain returned for every query variation.
    dupes = ScriptedSearchProvider(
        {
            "yoga": [
                SearchResult(
                    title="Yoga Yoga",
                    link="https://www.yogayoga.com/a",
                ),
                SearchResult(
                    title="Yoga Yoga Again",
                    link="https://yogayoga.com/b",
                ),
                SearchResult(
                    title="Other Studio",
                    link="https://otherstudioaustin.com",
                ),
            ]
        }
    )

    candidates = await discover_candidates(
        icp,
        search_service=SearchService(dupes),
        step_log_repo=AgentStepLogRepository(),
        pipeline_run_id=run.id,
    )

    domains = [c["domain"] for c in candidates]
    assert domains.count("yogayoga.com") == 1
    assert len(domains) == len(set(domains))
    assert len(dupes.calls) >= 3  # multiple query variations executed


@pytest.mark.asyncio
async def test_serper_bad_key_raises_external_service_error():
    from services.search_service import SerperSearchProvider

    provider = SerperSearchProvider(
        api_key="bad-key-definitely-invalid",
        base_url="https://google.serper.dev/search",
    )
    with pytest.raises(ExternalServiceError):
        await SearchService(provider).search("yoga studios in Austin")
