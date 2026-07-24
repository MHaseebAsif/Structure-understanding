from datetime import datetime, timezone
from typing import Any

from config.constants import AGENT_NAMES, AgentStepStatus, PipelineRunStatus
from exceptions.custom_exception import NotFoundError, ValidationError
from repositories import AgentStepLogRepository, PipelineRunRepository
from schemas.pipeline import (
    PipelineCreateRequest,
    PipelineDetailResponse,
    PipelineResponse,
)


def build_pipeline_service() -> "PipelineService":
    """Factory used by Celery/graph so tasks never import repositories."""
    return PipelineService(
        pipeline_repo=PipelineRunRepository(),
        step_log_repo=AgentStepLogRepository(),
    )


class PipelineService:
    def __init__(
        self,
        pipeline_repo: PipelineRunRepository,
        step_log_repo: AgentStepLogRepository,
        rate_limiter: Any | None = None,
    ) -> None:
        self._pipeline_repo = pipeline_repo
        self._step_log_repo = step_log_repo
        self._rate_limiter = rate_limiter

    def _limiter(self) -> Any:
        if self._rate_limiter is None:
            from middleware.rate_limit_middleware import get_pipeline_rate_limiter

            self._rate_limiter = get_pipeline_rate_limiter()
        return self._rate_limiter

    @property
    def pipeline_repo(self) -> PipelineRunRepository:
        return self._pipeline_repo

    @property
    def step_log_repo(self) -> AgentStepLogRepository:
        return self._step_log_repo

    async def create_pipeline(
        self,
        tenant_id: int,
        user_id: int,
        request: PipelineCreateRequest,
        *,
        defer_execution: bool = False,
    ) -> PipelineResponse:
        # Redis per-tenant concurrent + daily limits (raises RateLimitError).
        limiter = self._limiter()
        limiter.acquire(tenant_id)
        try:
            icp_input = request.model_dump()
            run = await self._pipeline_repo.create(
                tenant_id=tenant_id,
                user_id=user_id,
                icp_input=icp_input,
                status=PipelineRunStatus.PENDING,
            )

            await self._step_log_repo.bulk_create_for_pipeline(
                run.id,
                [
                    {
                        "agent_name": agent.value,
                        "status": AgentStepStatus.PENDING,
                    }
                    for agent in AGENT_NAMES
                ],
            )

            # Lazy import avoids circular import (service ↔ tasks package).
            from tasks import run_pipeline

            if defer_execution:
                # Yield back to the caller (Compass ack / SSE subscribe) before
                # eager Celery runs the graph on this same event loop.
                import asyncio

                run_id = str(run.id)

                async def _enqueue_after_ack() -> None:
                    await asyncio.sleep(0.05)
                    run_pipeline.delay(run_id)

                asyncio.create_task(_enqueue_after_ack())
            else:
                run_pipeline.delay(str(run.id))
            return PipelineResponse.model_validate(run)
        except Exception:
            limiter.release(tenant_id)
            raise

    async def get_cost(
        self, pipeline_run_id: int, tenant_id: int
    ) -> dict:
        from helpers.cost_tracker_helper import get_cost_summary

        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")
        return get_cost_summary(pipeline_run_id)

    async def list_pipelines(
        self,
        tenant_id: int,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> list[PipelineResponse]:
        runs = await self._pipeline_repo.list_by_tenant(
            tenant_id, offset=offset, limit=limit
        )
        return [PipelineResponse.model_validate(run) for run in runs]

    async def delete_pipelines(
        self, tenant_id: int, pipeline_ids: list[int]
    ) -> int:
        """Permanently deletes the given pipelines (tenant-scoped) and
        everything under them (leads, agent step logs cascade at the DB
        level). Returns how many were actually deleted."""
        return await self._pipeline_repo.delete_by_tenant(
            tenant_id, ids=pipeline_ids
        )

    async def cancel_pipeline(
        self, pipeline_run_id: int, tenant_id: int
    ) -> PipelineResponse:
        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")

        terminal = {
            PipelineRunStatus.COMPLETED,
            PipelineRunStatus.FAILED,
            PipelineRunStatus.CANCELLED,
        }
        if run.status in terminal:
            raise ValidationError(
                f"Pipeline cannot be cancelled from status '{run.status}'"
            )

        updated = await self._pipeline_repo.update_status(
            tenant_id,
            pipeline_run_id,
            PipelineRunStatus.CANCELLED,
            completed_at=datetime.now(timezone.utc),
            reason="cancelled_by_user",
        )
        if updated is None:
            raise NotFoundError("Pipeline not found")

        try:
            from helpers import publish

            publish(
                pipeline_run_id,
                {
                    "agent": "pipeline",
                    "status": "cancelled",
                    "pipeline_run_id": pipeline_run_id,
                },
            )
        except Exception:  # noqa: BLE001
            pass

        self._limiter().release(tenant_id)
        return PipelineResponse.model_validate(updated)

    async def get_pipeline_detail(
        self, pipeline_run_id: int, tenant_id: int
    ) -> PipelineDetailResponse:
        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")

        steps = await self._step_log_repo.list_by_pipeline(run.id)
        await run.fetch_related("leads")

        return PipelineDetailResponse(
            id=run.id,
            status=run.status,
            icp_input=run.icp_input,
            created_at=run.created_at,
            completed_at=run.completed_at,
            agent_steps=steps,
            leads=list(run.leads),
        )

    async def execute_agent_graph(self, pipeline_run_id: int) -> None:
        """Load run ICP and invoke the LangGraph with injected repositories."""
        from services.agents.graph import invoke_pipeline_graph

        run = await self._pipeline_repo.get_by_id(pipeline_run_id)
        if run is None:
            raise NotFoundError("Pipeline not found")

        await invoke_pipeline_graph(
            pipeline_run_id=run.id,
            tenant_id=run.tenant_id,
            icp=run.icp_input or {},
            step_log_repo=self._step_log_repo,
            pipeline_repo=self._pipeline_repo,
        )
