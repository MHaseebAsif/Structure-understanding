"""Lead read/reenrich orchestration — repositories only for SQL."""

from __future__ import annotations

from typing import Any

from config.constants import FlagColor
from exceptions.custom_exception import NotFoundError, ValidationError
from repositories import EnrichmentCacheRepository, LeadRepository, PipelineRunRepository
from schemas.lead import LeadDetailResponse, LeadListItem


class LeadService:
    def __init__(
        self,
        lead_repo: LeadRepository,
        pipeline_repo: PipelineRunRepository,
        cache_repo: EnrichmentCacheRepository | None = None,
        search_service: Any | None = None,
    ) -> None:
        self._lead_repo = lead_repo
        self._pipeline_repo = pipeline_repo
        self._cache_repo = cache_repo
        self._search_service = search_service

    async def list_pipeline_leads(
        self,
        *,
        tenant_id: int,
        pipeline_id: int,
        sort: str | None = "fit_score",
        flag: str | None = None,
    ) -> list[LeadListItem]:
        run = await self._pipeline_repo.find_by_id_and_tenant(tenant_id, pipeline_id)
        if run is None:
            raise NotFoundError("Pipeline not found")

        flag_value: FlagColor | None = None
        if flag is not None:
            try:
                flag_value = FlagColor(flag.lower())
            except ValueError as exc:
                raise ValidationError("flag must be green, yellow, or red") from exc

        leads = await self._lead_repo.list_by_pipeline(
            pipeline_id,
            flag=flag_value,
            sort=sort,
        )
        return [LeadListItem.model_validate(lead) for lead in leads]

    async def get_lead_detail(
        self, *, tenant_id: int, lead_id: int
    ) -> LeadDetailResponse:
        lead = await self._lead_repo.find_by_id_and_tenant(tenant_id, lead_id)
        if lead is None:
            raise NotFoundError("Lead not found")
        return LeadDetailResponse(
            id=lead.id,
            pipeline_run_id=lead.pipeline_run_id,
            company_name=lead.company_name,
            website=lead.website,
            tech_stack=list(lead.tech_stack or []),
            recent_news=lead.recent_news,
            decision_maker=lead.decision_maker,
            contact_email=lead.contact_email,
            fit_score=lead.fit_score,
            flag=lead.flag.value if lead.flag is not None else None,
            reasoning=lead.reasoning,
            opener_line=lead.opener_line,
            sequence=lead.sequence,
            outreach_status=lead.outreach_status.value if lead.outreach_status is not None else None,
            outreach_sent_at=lead.outreach_sent_at,
            created_at=lead.created_at,
        )

    async def reenrich_lead(
        self, *, tenant_id: int, lead_id: int
    ) -> LeadDetailResponse:
        from services.agents.enrichment_agent import enrich_candidates
        from services.search_service import build_search_service

        lead = await self._lead_repo.find_by_id_and_tenant(tenant_id, lead_id)
        if lead is None:
            raise NotFoundError("Lead not found")

        cache_repo = self._cache_repo or EnrichmentCacheRepository()
        search_service = self._search_service or build_search_service()

        candidate = {
            "id": lead.id,
            "company_name": lead.company_name,
            "website": lead.website,
        }
        enriched, _stats = await enrich_candidates(
            [candidate],
            cache_repo=cache_repo,
            search_service=search_service,
        )
        if not enriched:
            raise ValidationError("Enrichment produced no result")

        data = enriched[0]
        updated = await self._lead_repo.bulk_create_or_update(
            lead.pipeline_run_id,
            [
                {
                    "id": lead.id,
                    "company_name": data.get("company_name") or lead.company_name,
                    "website": data.get("website") or lead.website,
                    "tech_stack": data.get("tech_stack") or [],
                    "recent_news": data.get("recent_news"),
                    "decision_maker": data.get("decision_maker"),
                }
            ],
        )
        return await self.get_lead_detail(tenant_id=tenant_id, lead_id=updated[0].id)
