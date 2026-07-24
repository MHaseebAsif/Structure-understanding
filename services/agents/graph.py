"""LangGraph orchestration for the lead pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from config.constants import AgentName, AgentStepStatus, PipelineRunStatus, YELLOW_THRESHOLD
from repositories import (
    AgentStepLogRepository,
    EnrichmentCacheRepository,
    LeadRepository,
    PipelineRunRepository,
)
from utils.logger import get_logger

logger = get_logger("leadforge.graph")

COST_CEILING_REASON = "cost_ceiling_exceeded"


class PipelineState(TypedDict, total=False):
    icp: dict[str, Any]
    candidates: list[dict[str, Any]]
    enriched: list[dict[str, Any]]
    relayed: list[dict[str, Any]]
    qualified: list[dict[str, Any]]
    personalized: list[dict[str, Any]]
    final_leads: list[dict[str, Any]]
    pipeline_run_id: int
    tenant_id: int
    halted: bool
    halt_reason: str


def _publish(pipeline_run_id: int, agent: str, status: str, **extra: Any) -> None:
    from helpers import progress_event, publish

    publish(
        pipeline_run_id,
        progress_event(
            agent,
            status,
            pipeline_run_id=pipeline_run_id,
            **extra,
        ),
    )


def _release_rate_limit(tenant_id: int) -> None:
    try:
        from middleware.rate_limit_middleware import get_pipeline_rate_limiter

        get_pipeline_rate_limiter().release(tenant_id)
    except Exception:  # noqa: BLE001
        pass


async def _set_step_status(
    step_log_repo: AgentStepLogRepository,
    pipeline_run_id: int,
    agent_name: str,
    status: AgentStepStatus,
) -> None:
    steps = await step_log_repo.list_by_pipeline(pipeline_run_id)
    step = next((s for s in steps if s.agent_name == agent_name), None)
    if step is None:
        return
    now = datetime.now(timezone.utc)
    if status == AgentStepStatus.RUNNING:
        await step_log_repo.update_status(step.id, status, started_at=now)
    elif status == AgentStepStatus.DONE:
        await step_log_repo.update_status(step.id, status, completed_at=now)
    else:
        await step_log_repo.update_status(step.id, status)


async def _halt_for_cost_ceiling(
    *,
    pipeline_repo: PipelineRunRepository,
    step_log_repo: AgentStepLogRepository,
    tenant_id: int,
    run_id: int,
    agent_name: str,
) -> dict[str, Any]:
    await pipeline_repo.update_status(
        tenant_id,
        run_id,
        PipelineRunStatus.FAILED,
        completed_at=datetime.now(timezone.utc),
        reason=COST_CEILING_REASON,
    )
    await _set_step_status(
        step_log_repo, run_id, agent_name, AgentStepStatus.FAILED
    )
    _publish(
        run_id,
        "pipeline",
        "failed",
        reason=COST_CEILING_REASON,
    )
    _release_rate_limit(tenant_id)
    return {"halted": True, "halt_reason": COST_CEILING_REASON}


async def _halt_if_cancelled(
    *,
    pipeline_repo: PipelineRunRepository,
    tenant_id: int,
    run_id: int,
) -> dict[str, Any] | None:
    """Cooperative cancel between agent stages (set via POST .../cancel)."""
    run = await pipeline_repo.find_by_id_and_tenant(tenant_id, run_id)
    if run is None or run.status != PipelineRunStatus.CANCELLED:
        return None
    _publish(run_id, "pipeline", "cancelled")
    return {"halted": True, "halt_reason": "cancelled"}


def _make_nodes(
    step_log_repo: AgentStepLogRepository,
    pipeline_repo: PipelineRunRepository,
    search_service: Any,
    cache_repo: EnrichmentCacheRepository,
    lead_repo: LeadRepository,
    llm_invoke: Any = None,
):
    async def discovery_node(state: PipelineState) -> dict[str, Any]:
        from services.agents.discovery_agent import discover_candidates

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.DISCOVERY
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.DISCOVERY, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.DISCOVERY, "running")

        icp = state.get("icp") or {}
        if icp.get("force_empty_candidates"):
            candidates: list[dict[str, Any]] = []
        else:
            candidates = await discover_candidates(
                icp,
                search_service=search_service,
                step_log_repo=step_log_repo,
                pipeline_run_id=run_id,
            )

        await _set_step_status(
            step_log_repo, run_id, AgentName.DISCOVERY, AgentStepStatus.DONE
        )
        _publish(run_id, AgentName.DISCOVERY, "done", count=len(candidates))
        return {"candidates": candidates}

    async def enrichment_node(state: PipelineState) -> dict[str, Any]:
        from services.agents.enrichment_agent import enrich_candidates

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        if state.get("halted"):
            return {
                "halted": True,
                "halt_reason": state.get("halt_reason") or "cancelled",
            }
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.ENRICHMENT
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.ENRICHMENT, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.ENRICHMENT, "running")

        enriched, stats = await enrich_candidates(
            state.get("candidates") or [],
            cache_repo=cache_repo,
            search_service=search_service,
        )
        _publish(
            run_id,
            AgentName.ENRICHMENT,
            "progress",
            cache_hits=stats.cache_hits,
            cache_misses=stats.cache_misses,
            failures=stats.failures,
        )

        await _set_step_status(
            step_log_repo, run_id, AgentName.ENRICHMENT, AgentStepStatus.DONE
        )
        _publish(run_id, AgentName.ENRICHMENT, "done", count=len(enriched))
        return {"enriched": enriched}

    async def relay_node(state: PipelineState) -> dict[str, Any]:
        from services.agents.relay_agent import find_contact_emails

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        if state.get("halted"):
            return {
                "halted": True,
                "halt_reason": state.get("halt_reason") or "cancelled",
            }
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.RELAY
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.RELAY, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.RELAY, "running")

        relayed, stats = await find_contact_emails(state.get("enriched") or [])

        await _set_step_status(
            step_log_repo, run_id, AgentName.RELAY, AgentStepStatus.DONE
        )
        _publish(run_id, AgentName.RELAY, "done", count=stats.found)
        return {"relayed": relayed}

    async def qualification_node(state: PipelineState) -> dict[str, Any]:
        from exceptions.custom_exception import CostCeilingExceededError
        from helpers.cost_tracker_helper import cost_exceeds_ceiling
        from helpers.llm_cost_helper import make_cost_aware_llm_invoke
        from services.agents.qualification_agent import (
            default_claude_invoke,
            qualify_leads,
        )

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        if state.get("halt_reason") == "cancelled":
            return {"halted": True, "halt_reason": "cancelled"}
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        if state.get("halted") or cost_exceeds_ceiling(run_id):
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.QUALIFICATION,
            )

        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.QUALIFICATION
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.QUALIFICATION, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.QUALIFICATION, "running")

        invoker = make_cost_aware_llm_invoke(
            run_id,
            llm_invoke or default_claude_invoke,
            agent=AgentName.QUALIFICATION.value,
        )
        try:
            qualified = await qualify_leads(
                state.get("relayed") or state.get("enriched") or [],
                icp=state.get("icp") or {},
                pipeline_run_id=run_id,
                lead_repo=lead_repo,
                llm_invoke=invoker,
            )
        except CostCeilingExceededError:
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.QUALIFICATION,
            )

        await _set_step_status(
            step_log_repo, run_id, AgentName.QUALIFICATION, AgentStepStatus.DONE
        )
        green_count = sum(1 for lead in qualified if str(lead.get("flag")) == "green")
        _publish(
            run_id,
            AgentName.QUALIFICATION,
            "done",
            count=len(qualified),
            green_count=green_count,
        )
        return {"qualified": qualified}

    async def personalization_node(state: PipelineState) -> dict[str, Any]:
        from exceptions.custom_exception import CostCeilingExceededError
        from helpers.cost_tracker_helper import cost_exceeds_ceiling
        from helpers.llm_cost_helper import make_cost_aware_llm_invoke
        from services.agents.personalization_agent import (
            default_claude_invoke,
            personalize_leads,
        )

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        if state.get("halt_reason") == "cancelled":
            return {"halted": True, "halt_reason": "cancelled"}
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        if state.get("halted") or cost_exceeds_ceiling(run_id):
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.PERSONALIZATION,
            )

        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.PERSONALIZATION
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.PERSONALIZATION, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.PERSONALIZATION, "running")

        invoker = make_cost_aware_llm_invoke(
            run_id,
            llm_invoke or default_claude_invoke,
            agent=AgentName.PERSONALIZATION.value,
        )
        try:
            personalized = await personalize_leads(
                tenant_id=tenant_id,
                pipeline_run_id=run_id,
                lead_repo=lead_repo,
                qualified=state.get("qualified") or [],
                llm_invoke=invoker,
            )
        except CostCeilingExceededError:
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.PERSONALIZATION,
            )

        await _set_step_status(
            step_log_repo, run_id, AgentName.PERSONALIZATION, AgentStepStatus.DONE
        )
        _publish(
            run_id, AgentName.PERSONALIZATION, "done", count=len(personalized)
        )
        return {"personalized": personalized}

    async def outreach_node(state: PipelineState) -> dict[str, Any]:
        from exceptions.custom_exception import CostCeilingExceededError
        from helpers.cost_tracker_helper import cost_exceeds_ceiling
        from helpers.llm_cost_helper import make_cost_aware_llm_invoke
        from services.agents.outreach_agent import (
            default_claude_invoke,
            generate_outreach_sequences,
        )

        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]
        if state.get("halt_reason") == "cancelled":
            return {"halted": True, "halt_reason": "cancelled"}
        cancelled = await _halt_if_cancelled(
            pipeline_repo=pipeline_repo, tenant_id=tenant_id, run_id=run_id
        )
        if cancelled is not None:
            return cancelled
        if state.get("halted") or cost_exceeds_ceiling(run_id):
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.OUTREACH,
            )

        await pipeline_repo.update_status(
            tenant_id, run_id, PipelineRunStatus.OUTREACH
        )
        await _set_step_status(
            step_log_repo, run_id, AgentName.OUTREACH, AgentStepStatus.RUNNING
        )
        _publish(run_id, AgentName.OUTREACH, "running")

        invoker = make_cost_aware_llm_invoke(
            run_id,
            llm_invoke or default_claude_invoke,
            agent=AgentName.OUTREACH.value,
        )
        try:
            personalized = await generate_outreach_sequences(
                state.get("personalized") or [],
                tenant_id=tenant_id,
                pipeline_run_id=run_id,
                lead_repo=lead_repo,
                pipeline_repo=pipeline_repo,
                llm_invoke=invoker,
                mark_completed=True,
            )
        except CostCeilingExceededError:
            return await _halt_for_cost_ceiling(
                pipeline_repo=pipeline_repo,
                step_log_repo=step_log_repo,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_name=AgentName.OUTREACH,
            )

        await _set_step_status(
            step_log_repo, run_id, AgentName.OUTREACH, AgentStepStatus.DONE
        )
        _publish(run_id, AgentName.OUTREACH, "done", count=len(personalized))
        return {"personalized": personalized}

    async def finalize_node(state: PipelineState) -> dict[str, Any]:
        run_id = state["pipeline_run_id"]
        tenant_id = state["tenant_id"]

        run = await pipeline_repo.find_by_id_and_tenant(tenant_id, run_id)
        if run is not None and run.status in (
            PipelineRunStatus.FAILED,
            PipelineRunStatus.CANCELLED,
        ):
            # Cancel already released the concurrent slot in PipelineService.
            if run.status == PipelineRunStatus.FAILED:
                _release_rate_limit(tenant_id)
            return {
                "final_leads": state.get("qualified")
                or state.get("final_leads")
                or []
            }
        if state.get("halt_reason") == "cancelled":
            return {
                "final_leads": state.get("qualified")
                or state.get("final_leads")
                or []
            }

        # Skip path: personalization/outreach never ran — still close those logs.
        steps = await step_log_repo.list_by_pipeline(run_id)
        for agent in (AgentName.PERSONALIZATION, AgentName.OUTREACH):
            step = next((s for s in steps if s.agent_name == agent), None)
            if step is not None and step.status == AgentStepStatus.PENDING:
                await _set_step_status(
                    step_log_repo, run_id, agent, AgentStepStatus.RUNNING
                )
                _publish(run_id, agent, "running", skipped=True)
                await _set_step_status(
                    step_log_repo, run_id, agent, AgentStepStatus.DONE
                )
                _publish(run_id, agent, "done", skipped=True)

        qualified = state.get("qualified") or []
        personalized_by_id = {
            p["id"]: p for p in (state.get("personalized") or []) if "id" in p
        }
        final_leads: list[dict[str, Any]] = []
        for lead in qualified:
            lead_id = lead.get("id")
            if lead_id in personalized_by_id:
                final_leads.append(personalized_by_id[lead_id])
            else:
                # fit_score < YELLOW_THRESHOLD: kept in final_leads, no outreach.
                final_leads.append(lead)

        # Outreach marks completed after qualifying leads; skip-path still needs it.
        run = await pipeline_repo.find_by_id_and_tenant(tenant_id, run_id)
        if run is None or run.status != PipelineRunStatus.COMPLETED:
            await pipeline_repo.update_status(
                tenant_id,
                run_id,
                PipelineRunStatus.COMPLETED,
                completed_at=datetime.now(timezone.utc),
            )

        # Auto-sync green/yellow leads to the tenant CRM (OAuth HubSpot / sandbox).
        try:
            from services.crm_service import CrmService

            sync_result = await CrmService(lead_repo=lead_repo).sync_pipeline_leads(
                tenant_id=tenant_id, pipeline_run_id=run_id
            )
            _publish(
                run_id,
                "crm",
                "synced",
                pushed=sync_result.get("pushed", 0),
                provider=sync_result.get("provider"),
            )
        except Exception as exc:  # noqa: BLE001 — do not fail completed pipelines
            logger.info("crm auto-sync failed for run %s: %s", run_id, exc)
            _publish(run_id, "crm", "sync_failed", error=str(exc)[:200])

        _publish(run_id, "pipeline", "completed", final_count=len(final_leads))
        _release_rate_limit(tenant_id)
        return {"final_leads": final_leads}

    return {
        "discovery": discovery_node,
        "enrichment": enrichment_node,
        "relay": relay_node,
        "qualification": qualification_node,
        "personalization": personalization_node,
        "outreach": outreach_node,
        "finalize": finalize_node,
    }


def route_after_qualification(
    state: PipelineState,
) -> Literal["personalization", "finalize"]:
    if state.get("halted") or state.get("halt_reason") == "cancelled":
        return "finalize"
    qualified = state.get("qualified") or []
    if any((lead.get("fit_score") or 0) >= YELLOW_THRESHOLD for lead in qualified):
        return "personalization"
    return "finalize"


def build_pipeline_graph(
    step_log_repo: AgentStepLogRepository,
    pipeline_repo: PipelineRunRepository,
    search_service: Any | None = None,
    cache_repo: EnrichmentCacheRepository | None = None,
    lead_repo: LeadRepository | None = None,
    llm_invoke: Any = None,
):
    if search_service is None:
        from services.search_service import build_search_service

        search_service = build_search_service()
    if cache_repo is None:
        cache_repo = EnrichmentCacheRepository()
    if lead_repo is None:
        lead_repo = LeadRepository()
    nodes = _make_nodes(
        step_log_repo,
        pipeline_repo,
        search_service,
        cache_repo,
        lead_repo,
        llm_invoke=llm_invoke,
    )
    graph = StateGraph(PipelineState)
    graph.add_node("discovery", nodes["discovery"])
    graph.add_node("enrichment", nodes["enrichment"])
    graph.add_node("relay", nodes["relay"])
    graph.add_node("qualification", nodes["qualification"])
    graph.add_node("personalization", nodes["personalization"])
    graph.add_node("outreach", nodes["outreach"])
    graph.add_node("finalize", nodes["finalize"])

    graph.add_edge(START, "discovery")
    graph.add_edge("discovery", "enrichment")
    graph.add_edge("enrichment", "relay")
    graph.add_edge("relay", "qualification")
    graph.add_conditional_edges(
        "qualification",
        route_after_qualification,
        {
            "personalization": "personalization",
            "finalize": "finalize",
        },
    )
    graph.add_edge("personalization", "outreach")
    graph.add_edge("outreach", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


async def invoke_pipeline_graph(
    *,
    pipeline_run_id: int,
    tenant_id: int,
    icp: dict[str, Any],
    step_log_repo: AgentStepLogRepository,
    pipeline_repo: PipelineRunRepository,
    search_service: Any | None = None,
    cache_repo: EnrichmentCacheRepository | None = None,
    lead_repo: LeadRepository | None = None,
    llm_invoke: Any = None,
) -> dict[str, Any]:
    app = build_pipeline_graph(
        step_log_repo,
        pipeline_repo,
        search_service=search_service,
        cache_repo=cache_repo,
        lead_repo=lead_repo,
        llm_invoke=llm_invoke,
    )
    initial: PipelineState = {
        "icp": icp,
        "candidates": [],
        "enriched": [],
        "relayed": [],
        "qualified": [],
        "personalized": [],
        "final_leads": [],
        "pipeline_run_id": pipeline_run_id,
        "tenant_id": tenant_id,
    }
    return await app.ainvoke(initial)


async def run_agent_graph(pipeline_run_id: int) -> None:
    """Entrypoint used by Celery — injects repos into the compiled graph."""
    from services import build_pipeline_service

    service = build_pipeline_service()
    await service.execute_agent_graph(pipeline_run_id)
