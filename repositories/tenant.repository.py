from models.tenant import Tenant
from repositories.base_repository import BaseRepository


class TenantRepository(BaseRepository[Tenant]):
    def __init__(self) -> None:
        super().__init__(Tenant)

    async def find_by_api_key(self, api_key: str) -> Tenant | None:
        return await self.model.get_or_none(api_key=api_key)
