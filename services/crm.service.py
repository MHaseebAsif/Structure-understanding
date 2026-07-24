"""CRM push for green/yellow leads — provider interface + implementations."""

from __future__ import annotations

import json
from typing import Any, Protocol
from uuid import uuid4

import httpx
import redis

from config.constants import FlagColor, PipelineRunStatus
from config.settings import get_settings
from exceptions.custom_exception import (
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from repositories import LeadRepository, PipelineRunRepository
from utils.logger import get_logger

logger = get_logger("leadforge.crm")


class CrmProvider(Protocol):
    async def push_leads(self, leads: list[dict[str, Any]]) -> list[str]:
        """Create or update CRM records; return provider record ids."""
        ...


class SandboxCrmProvider:
    """In-Redis sandbox CRM so tests can assert real persisted records."""

    def __init__(self, *, bucket: str = "default") -> None:
        self._bucket = bucket

    def _key(self) -> str:
        return f"crm:sandbox:{self._bucket}"

    def _client(self) -> redis.Redis:
        return redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)

    async def push_leads(self, leads: list[dict[str, Any]]) -> list[str]:
        client = self._client()
        ids: list[str] = []
        try:
            for lead in leads:
                existing = lead.get("crm_external_id")
                record_id = (
                    str(existing)
                    if existing
                    else f"sandbox_{uuid4().hex[:12]}"
                )
                body = {k: v for k, v in lead.items() if k != "id"}
                payload = {"id": record_id, "lead_id": lead.get("id"), **body}
                client.rpush(self._key(), json.dumps(payload, default=str))
                ids.append(record_id)
            client.expire(self._key(), 60 * 60 * 24 * 7)
        finally:
            client.close()
        return ids

    def list_records(self) -> list[dict[str, Any]]:
        client = self._client()
        try:
            raw = client.lrange(self._key(), 0, -1)
            return [json.loads(item) for item in raw]
        finally:
            client.close()

    def clear(self) -> None:
        client = self._client()
        try:
            client.delete(self._key())
        finally:
            client.close()


class HubSpotCrmProvider:
    """HubSpot CRM contacts API — uses a per-tenant OAuth access token."""

    def __init__(self, access_token: str | None = None) -> None:
        self._token = access_token or get_settings().HUBSPOT_ACCESS_TOKEN

    async def push_leads(self, leads: list[dict[str, Any]]) -> list[str]:
        if not self._token:
            raise ExternalServiceError("HubSpot access token is not configured")

        ids: list[str] = []
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            for lead in leads:
                dm = lead.get("decision_maker") or {}
                if not isinstance(dm, dict):
                    dm = {}
                props = {
                    "company": str(lead.get("company_name") or ""),
                    "website": str(lead.get("website") or ""),
                    "firstname": str(
                        dm.get("name") or lead.get("company_name") or "Lead"
                    ),
                    "jobtitle": str(dm.get("title") or ""),
                    "lifecyclestage": "lead",
                }
                external_id = lead.get("crm_external_id")
                if external_id:
                    response = await client.patch(
                        f"https://api.hubapi.com/crm/v3/objects/contacts/{external_id}",
                        headers=headers,
                        json={"properties": props},
                    )
                else:
                    response = await client.post(
                        "https://api.hubapi.com/crm/v3/objects/contacts",
                        headers=headers,
                        json={"properties": props},
                    )
                if response.status_code >= 400:
                    logger.info("hubspot push failed: %s", response.text)
                    raise ExternalServiceError(
                        f"HubSpot push failed ({response.status_code})"
                    )
                body = response.json()
                ids.append(str(body.get("id") or external_id or ""))
        return ids


async def build_crm_provider(
    *,
    tenant_id: int | None = None,
    access_token: str | None = None,
) -> CrmProvider:
    settings = get_settings()
    provider = (settings.CRM_PROVIDER or "sandbox").strip().lower()
    if provider == "hubspot":
        token = access_token
        if not token and tenant_id is not None:
            from services.hubspot_oauth_service import HubSpotOAuthService

            token = await HubSpotOAuthService().get_valid_access_token(tenant_id)
        if not token:
            token = settings.HUBSPOT_ACCESS_TOKEN or None
        if not token:
            raise ExternalServiceError(
                "HubSpot is not connected; complete OAuth first"
            )
        return HubSpotCrmProvider(access_token=token)
    return SandboxCrmProvider(bucket=str(tenant_id or "default"))


class CrmService:
    def __init__(
        self,
        lead_repo: LeadRepository,
        pipeline_repo: PipelineRunRepository | None = None,
        provider: CrmProvider | None = None,
    ) -> None:
        self._lead_repo = lead_repo
        self._pipeline_repo = pipeline_repo or PipelineRunRepository()
        self._provider = provider

    async def push_to_crm(
        self, *, tenant_id: int, pipeline_run_id: int
    ) -> dict[str, Any]:
        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")
        if run.status != PipelineRunStatus.COMPLETED:
            raise ValidationError(
                "CRM export is only available after the pipeline has completed"
            )
        return await self.sync_pipeline_leads(
            tenant_id=tenant_id, pipeline_run_id=pipeline_run_id
        )

    async def sync_pipeline_leads(
        self, *, tenant_id: int, pipeline_run_id: int
    ) -> dict[str, Any]:
        """Push green/yellow leads for a run and persist crm_external_id."""
        green = await self._lead_repo.filter_by_flag(tenant_id, FlagColor.GREEN)
        yellow = await self._lead_repo.filter_by_flag(tenant_id, FlagColor.YELLOW)
        eligible = [
            lead
            for lead in (*green, *yellow)
            if lead.pipeline_run_id == pipeline_run_id
        ]

        payloads = [
            {
                "id": lead.id,
                "company_name": lead.company_name,
                "website": lead.website,
                "tech_stack": lead.tech_stack,
                "recent_news": lead.recent_news,
                "decision_maker": lead.decision_maker,
                "fit_score": lead.fit_score,
                "flag": lead.flag.value if hasattr(lead.flag, "value") else lead.flag,
                "opener_line": lead.opener_line,
                "pipeline_run_id": pipeline_run_id,
                "crm_external_id": lead.crm_external_id,
            }
            for lead in eligible
        ]

        provider = self._provider or await build_crm_provider(tenant_id=tenant_id)
        record_ids = await provider.push_leads(payloads)

        for lead, record_id in zip(eligible, record_ids, strict=False):
            if record_id:
                await self._lead_repo.set_crm_external_id(lead.id, record_id)

        return {
            "pushed": len(record_ids),
            "record_ids": record_ids,
            "provider": type(provider).__name__,
        }
