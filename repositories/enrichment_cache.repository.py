from datetime import datetime, timezone
from typing import Any

from models.enrichment_cache import EnrichmentCache
from repositories.base_repository import BaseRepository


class EnrichmentCacheRepository(BaseRepository[EnrichmentCache]):
    def __init__(self) -> None:
        super().__init__(EnrichmentCache)

    async def find_valid_by_domain(self, domain: str) -> EnrichmentCache | None:
        return await self.model.filter(
            domain=domain,
            expires_at__gt=datetime.now(timezone.utc),
        ).first()

    async def upsert(
        self,
        domain: str,
        enrichment_data: dict[str, Any],
        expires_at: datetime,
    ) -> EnrichmentCache:
        existing = await self.model.get_or_none(domain=domain)
        if existing is None:
            return await self.create(
                domain=domain,
                enrichment_data=enrichment_data,
                expires_at=expires_at,
            )
        existing.enrichment_data = enrichment_data
        existing.expires_at = expires_at
        await existing.save()
        return existing
