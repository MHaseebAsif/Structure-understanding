from typing import Annotated, Any

from fastapi import APIRouter, Depends

from helpers import get_tenant_service
from middleware import require_crm_connected
from models.tenant import Tenant
from services import TenantService

router = APIRouter(prefix="/tenant", tags=["tenant"])


@router.get("/quota")
async def get_tenant_quota(
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> dict[str, Any]:
    return await tenant_service.get_quota(tenant.id)
