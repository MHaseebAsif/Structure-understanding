"""Tenant-scoped operational queries (quota, etc.)."""

from __future__ import annotations

from typing import Any

from config.settings import get_settings


class TenantService:
    def __init__(self, rate_limiter: Any | None = None) -> None:
        self._rate_limiter = rate_limiter

    def _limiter(self) -> Any:
        if self._rate_limiter is None:
            from middleware.rate_limit_middleware import get_pipeline_rate_limiter

            self._rate_limiter = get_pipeline_rate_limiter()
        return self._rate_limiter

    async def get_quota(self, tenant_id: int) -> dict[str, Any]:
        """
        Quota against Step 19 Redis counters.

        Daily + concurrent limits are enforced; there is no separate monthly
        counter yet, so ``runs_this_month`` mirrors today until that exists.
        """
        settings = get_settings()
        limiter = self._limiter()
        daily_used = limiter.daily_count(tenant_id)
        concurrent_used = limiter.concurrent_count(tenant_id)
        daily_limit = int(settings.MAX_PIPELINE_RUNS_PER_DAY)
        concurrent_limit = int(settings.MAX_CONCURRENT_PIPELINE_RUNS)
        return {
            "runs_today": daily_used,
            "daily_limit": daily_limit,
            "daily_remaining": max(0, daily_limit - daily_used),
            "concurrent_active": concurrent_used,
            "concurrent_limit": concurrent_limit,
            "runs_this_month": daily_used,
            "monthly_limit": None,
            "note": "Monthly limits are not enforced yet; daily + concurrent apply.",
        }
