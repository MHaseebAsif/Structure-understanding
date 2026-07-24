from models.user import User
from repositories.base_repository import BaseRepository


class UserRepository(BaseRepository[User]):
    def __init__(self) -> None:
        super().__init__(User)

    async def find_by_email(self, tenant_id: int, email: str) -> User | None:
        return await self.model.get_or_none(tenant_id=tenant_id, email=email)

    async def find_by_email_global(self, email: str) -> User | None:
        """Lookup by email across tenants (login / signup uniqueness)."""
        return await self.model.get_or_none(email=email)
