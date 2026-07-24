"""Per-tenant Redis rate limits for pipeline runs."""

from __future__ import annotations

from datetime import datetime, timezone

import redis

from config.settings import get_settings
from exceptions.custom_exception import RateLimitError


def _client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)


def _concurrent_key(tenant_id: int) -> str:
    return f"tenant:{tenant_id}:pipeline:concurrent"


def _daily_key(tenant_id: int) -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"tenant:{tenant_id}:pipeline:daily:{day}"


class PipelineRateLimiter:
    """Redis-counter limiter: max concurrent runs and max runs/day per tenant."""

    def acquire(self, tenant_id: int) -> None:
        settings = get_settings()
        max_concurrent = int(settings.MAX_CONCURRENT_PIPELINE_RUNS)
        max_daily = int(settings.MAX_PIPELINE_RUNS_PER_DAY)
        client = _client()
        try:
            daily_key = _daily_key(tenant_id)
            concurrent_key = _concurrent_key(tenant_id)

            daily = int(client.incr(daily_key))
            if daily == 1:
                client.expire(daily_key, 60 * 60 * 36)
            if daily > max_daily:
                client.decr(daily_key)
                raise RateLimitError(
                    f"Daily pipeline run limit exceeded ({max_daily}/day)"
                )

            concurrent = int(client.incr(concurrent_key))
            if concurrent > max_concurrent:
                client.decr(concurrent_key)
                client.decr(daily_key)
                raise RateLimitError(
                    f"Concurrent pipeline run limit exceeded ({max_concurrent})"
                )
        finally:
            client.close()

    def release(self, tenant_id: int) -> None:
        """Release one concurrent slot when a run finishes (completed/failed)."""
        client = _client()
        try:
            key = _concurrent_key(tenant_id)
            current = int(client.get(key) or 0)
            if current > 0:
                client.decr(key)
        finally:
            client.close()

    def concurrent_count(self, tenant_id: int) -> int:
        client = _client()
        try:
            return int(client.get(_concurrent_key(tenant_id)) or 0)
        finally:
            client.close()

    def daily_count(self, tenant_id: int) -> int:
        client = _client()
        try:
            return int(client.get(_daily_key(tenant_id)) or 0)
        finally:
            client.close()

    def reset(self, tenant_id: int) -> None:
        """Test helper — clear counters for a tenant."""
        client = _client()
        try:
            client.delete(_concurrent_key(tenant_id), _daily_key(tenant_id))
        finally:
            client.close()


def get_pipeline_rate_limiter() -> PipelineRateLimiter:
    return PipelineRateLimiter()
