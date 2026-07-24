from datetime import datetime
from typing import Any

from config.constants import PipelineRunStatus
from models.pipeline_run import PipelineRun
from repositories.base_repository import BaseRepository


class PipelineRunRepository(BaseRepository[PipelineRun]):
    def __init__(self) -> None:
        super().__init__(PipelineRun)

    async def find_by_id_and_tenant(
        self, tenant_id: int, id: int
    ) -> PipelineRun | None:
        return await self.model.get_or_none(id=id, tenant_id=tenant_id)

    async def update_status(
        self,
        tenant_id: int,
        id: int,
        status: PipelineRunStatus,
        *,
        completed_at: datetime | None = None,
        reason: str | None = None,
    ) -> PipelineRun | None:
        run = await self.find_by_id_and_tenant(tenant_id, id)
        if run is None:
            return None
        updates: dict[str, Any] = {"status": status}
        if completed_at is not None:
            updates["completed_at"] = completed_at
        if reason is not None:
            updates["failure_reason"] = reason
        run.update_from_dict(updates)
        await run.save()
        return run

    async def count_active(self, tenant_id: int) -> int:
        return await self.model.filter(tenant_id=tenant_id).exclude(
            status__in=[
                PipelineRunStatus.COMPLETED,
                PipelineRunStatus.FAILED,
                PipelineRunStatus.CANCELLED,
            ]
        ).count()

    async def list_by_tenant(
        self, tenant_id: int, *, offset: int = 0, limit: int = 100
    ) -> list[PipelineRun]:
        return (
            await self.model.filter(tenant_id=tenant_id)
            .offset(offset)
            .limit(limit)
            .order_by("-created_at")
        )

    async def delete_by_tenant(
        self, tenant_id: int, ids: list[int] | None = None
    ) -> int:
        """
        Permanently deletes pipeline runs (always tenant-scoped, so this can
        never touch another tenant's data even if given a stray id). Leads
        and agent step logs cascade at the DB level; compass command logs
        keep their audit row with pipeline_run set to null.
        """
        query = self.model.filter(tenant_id=tenant_id)
        if ids is not None:
            query = query.filter(id__in=ids)
        return await query.delete()
