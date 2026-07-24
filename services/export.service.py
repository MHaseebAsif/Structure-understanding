"""Lead CSV export for completed pipeline runs."""

from __future__ import annotations

from config.constants import PipelineRunStatus
from exceptions.custom_exception import NotFoundError, ValidationError
from repositories import LeadRepository, PipelineRunRepository


class ExportService:
    def __init__(
        self,
        lead_repo: LeadRepository,
        pipeline_repo: PipelineRunRepository | None = None,
    ) -> None:
        self._lead_repo = lead_repo
        self._pipeline_repo = pipeline_repo or PipelineRunRepository()

    async def export_csv(self, *, tenant_id: int, pipeline_run_id: int) -> str:
        # Lazy import avoids helpers ↔ services circular init.
        from helpers.csv_helper import leads_to_csv

        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")
        if run.status != PipelineRunStatus.COMPLETED:
            raise ValidationError(
                "Export is only available after the pipeline has completed"
            )

        leads = await self._lead_repo.list_by_pipeline(pipeline_run_id)
        return leads_to_csv(leads)
