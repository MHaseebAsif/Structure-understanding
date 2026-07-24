from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from helpers import get_lead_service
from middleware import require_crm_connected
from models.tenant import Tenant
from schemas.lead import LeadDetailResponse, LeadListItem
from services import LeadService

router = APIRouter(tags=["leads"])


@router.get("/pipelines/{pipeline_id}/leads", response_model=list[LeadListItem])
async def list_pipeline_leads(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    lead_service: Annotated[LeadService, Depends(get_lead_service)],
    sort: Literal["fit_score", "id"] | None = Query(default="fit_score"),
    flag: Literal["green", "yellow", "red"] | None = Query(default=None),
) -> list[LeadListItem]:
    return await lead_service.list_pipeline_leads(
        tenant_id=tenant.id,
        pipeline_id=pipeline_id,
        sort=sort,
        flag=flag,
    )


@router.get("/leads/{lead_id}", response_model=LeadDetailResponse)
async def get_lead_detail(
    lead_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    lead_service: Annotated[LeadService, Depends(get_lead_service)],
) -> LeadDetailResponse:
    return await lead_service.get_lead_detail(tenant_id=tenant.id, lead_id=lead_id)


@router.post("/leads/{lead_id}/reenrich", response_model=LeadDetailResponse)
async def reenrich_lead(
    lead_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    lead_service: Annotated[LeadService, Depends(get_lead_service)],
) -> LeadDetailResponse:
    return await lead_service.reenrich_lead(tenant_id=tenant.id, lead_id=lead_id)
