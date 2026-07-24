from datetime import datetime, timezone
from typing import Any

from models.crm_contact import CrmContact
from repositories.base_repository import BaseRepository


class CrmContactRepository(BaseRepository[CrmContact]):
    def __init__(self) -> None:
        super().__init__(CrmContact)

    async def upsert(
        self,
        tenant_id: int,
        external_id: str,
        *,
        email: str | None = None,
        firstname: str | None = None,
        lastname: str | None = None,
        company: str | None = None,
        website: str | None = None,
        jobtitle: str | None = None,
        raw_properties: dict[str, Any] | None = None,
    ) -> CrmContact:
        existing = await self.model.get_or_none(
            tenant_id=tenant_id, external_id=str(external_id)
        )
        payload = {
            "email": email,
            "firstname": firstname,
            "lastname": lastname,
            "company": company,
            "website": website,
            "jobtitle": jobtitle,
            "raw_properties": raw_properties,
            "synced_at": datetime.now(timezone.utc),
        }
        if existing is None:
            return await self.model.create(
                tenant_id=tenant_id,
                external_id=str(external_id),
                **payload,
            )
        existing.update_from_dict(payload)
        await existing.save()
        return existing

    async def list_for_tenant(
        self,
        tenant_id: int,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> list[CrmContact]:
        return (
            await self.model.filter(tenant_id=tenant_id)
            .order_by("-synced_at", "id")
            .offset(offset)
            .limit(limit)
        )

    async def count_for_tenant(self, tenant_id: int) -> int:
        return await self.model.filter(tenant_id=tenant_id).count()
