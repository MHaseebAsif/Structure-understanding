from models.crm_connection import CrmConnection
from repositories.base_repository import BaseRepository


class CrmConnectionRepository(BaseRepository[CrmConnection]):
    def __init__(self) -> None:
        super().__init__(CrmConnection)

    async def get_by_tenant(self, tenant_id: int) -> CrmConnection | None:
        return await self.model.get_or_none(tenant_id=tenant_id)

    async def get_by_hub_id(self, hub_id: str) -> CrmConnection | None:
        return await self.model.get_or_none(hub_id=str(hub_id), provider="hubspot")

    async def upsert_for_tenant(
        self,
        tenant_id: int,
        *,
        provider: str = "hubspot",
        hub_id: str | None,
        access_token: str,
        refresh_token: str | None,
        expires_at,
        scopes: str | None,
        connected_by_user_id: int | None,
    ) -> CrmConnection:
        existing = await self.get_by_tenant(tenant_id)
        payload = {
            "provider": provider,
            "hub_id": hub_id,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
            "scopes": scopes,
            "connected_by_user_id": connected_by_user_id,
        }
        if existing is None:
            return await self.model.create(tenant_id=tenant_id, **payload)
        existing.update_from_dict(payload)
        await existing.save()
        return existing

    async def delete_for_tenant(self, tenant_id: int) -> bool:
        deleted = await self.model.filter(tenant_id=tenant_id).delete()
        return deleted > 0
