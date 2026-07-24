from typing import Annotated

from fastapi import Depends

from exceptions.custom_exception import AuthorizationError
from helpers.deps_helper import get_tenant_repository
from middleware.auth_middleware import get_current_user
from models.tenant import Tenant
from models.user import User
from repositories import TenantRepository


async def get_current_tenant(
    user: Annotated[User, Depends(get_current_user)],
    tenant_repo: Annotated[TenantRepository, Depends(get_tenant_repository)],
) -> Tenant:
    tenant = await tenant_repo.get_by_id(user.tenant_id)
    if tenant is None:
        raise AuthorizationError("Tenant not found")
    return tenant
