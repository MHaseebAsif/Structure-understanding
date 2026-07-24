from typing import Any

from config.constants import FlagColor
from models.lead import Lead
from repositories.base_repository import BaseRepository


class LeadRepository(BaseRepository[Lead]):
    def __init__(self) -> None:
        super().__init__(Lead)

    async def bulk_create_or_update(
        self, pipeline_run_id: int, leads: list[dict[str, Any]]
    ) -> list[Lead]:
        results: list[Lead] = []
        for data in leads:
            payload = {k: v for k, v in data.items() if k != "id"}
            payload["pipeline_run_id"] = pipeline_run_id

            existing: Lead | None = None
            lead_id = data.get("id")
            if lead_id is not None:
                existing = await self.model.get_or_none(
                    id=lead_id, pipeline_run_id=pipeline_run_id
                )
            elif "website" in data:
                existing = await self.model.get_or_none(
                    pipeline_run_id=pipeline_run_id, website=data["website"]
                )

            if existing is None:
                results.append(await self.model.create(**payload))
            else:
                existing.update_from_dict(payload)
                await existing.save()
                results.append(existing)
        return results

    async def list_by_pipeline(
        self,
        pipeline_run_id: int,
        *,
        flag: FlagColor | str | None = None,
        sort: str | None = None,
    ) -> list[Lead]:
        qs = self.model.filter(pipeline_run_id=pipeline_run_id)
        if flag is not None:
            qs = qs.filter(flag=flag)
        if sort == "fit_score":
            return await qs.order_by("-fit_score", "id")
        return await qs.order_by("id")

    async def filter_by_flag(self, tenant_id: int, flag: FlagColor) -> list[Lead]:
        return await self.model.filter(
            flag=flag, pipeline_run__tenant_id=tenant_id
        ).order_by("id")

    async def find_by_id_and_tenant(
        self, tenant_id: int, lead_id: int
    ) -> Lead | None:
        return await self.model.get_or_none(
            id=lead_id, pipeline_run__tenant_id=tenant_id
        )

    async def set_crm_external_id(
        self, lead_id: int, crm_external_id: str
    ) -> Lead | None:
        return await self.update(lead_id, crm_external_id=crm_external_id)
