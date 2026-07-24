from datetime import datetime
from typing import Any

from config.constants import AgentStepStatus
from models.agent_step_log import AgentStepLog
from repositories.base_repository import BaseRepository


class AgentStepLogRepository(BaseRepository[AgentStepLog]):
    def __init__(self) -> None:
        super().__init__(AgentStepLog)

    async def bulk_create_for_pipeline(
        self, pipeline_run_id: int, steps: list[dict[str, Any]]
    ) -> list[AgentStepLog]:
        objects = [
            self.model(pipeline_run_id=pipeline_run_id, **step) for step in steps
        ]
        await self.model.bulk_create(objects)
        return await self.list_by_pipeline(pipeline_run_id)

    async def update_status(
        self,
        id: int,
        status: AgentStepStatus,
        *,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        output: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> AgentStepLog | None:
        step = await self.get_by_id(id)
        if step is None:
            return None
        step.status = status
        if started_at is not None:
            step.started_at = started_at
        if completed_at is not None:
            step.completed_at = completed_at
        if output is not None:
            step.output = output
        if error_message is not None:
            step.error_message = error_message
        await step.save()
        return step

    async def list_by_pipeline(self, pipeline_run_id: int) -> list[AgentStepLog]:
        return await self.model.filter(pipeline_run_id=pipeline_run_id).order_by("id")
