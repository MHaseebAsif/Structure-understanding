from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from helpers import get_crm_service, get_export_service
from middleware import require_crm_connected
from models.tenant import Tenant
from services import CrmService, ExportService

router = APIRouter(prefix="/pipelines", tags=["export"])


@router.get("/{pipeline_id}/export/csv")
async def export_pipeline_csv(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    export_service: Annotated[ExportService, Depends(get_export_service)],
) -> Response:
    csv_text = await export_service.export_csv(
        tenant_id=tenant.id,
        pipeline_run_id=pipeline_id,
    )
    filename = f"pipeline-{pipeline_id}-leads.csv"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{pipeline_id}/export/crm")
async def export_pipeline_crm(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    crm_service: Annotated[CrmService, Depends(get_crm_service)],
) -> dict:
    return await crm_service.push_to_crm(
        tenant_id=tenant.id,
        pipeline_run_id=pipeline_id,
    )
