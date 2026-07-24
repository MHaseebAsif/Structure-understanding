"""Gate product routes until the tenant has a CRM connection."""

from typing import Annotated

from fastapi import Depends

from exceptions.custom_exception import CrmNotConnectedError
from models.tenant import Tenant
from middleware.tenant_middleware import get_current_tenant


async def require_crm_connected(
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
) -> Tenant:
    from services.hubspot_oauth_service import HubSpotOAuthService

    if not await HubSpotOAuthService().is_connected(tenant.id):
        raise CrmNotConnectedError()
    return tenant
