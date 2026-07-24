"""Token usage / cost estimates keyed by pipeline_run_id (Redis)."""

from __future__ import annotations

import json
from typing import Any

import redis

from config.settings import get_settings

# Rough USD per 1M tokens (gpt-4o-mini defaults).
_DEFAULT_INPUT_USD_PER_MTOK = 0.15
_DEFAULT_OUTPUT_USD_PER_MTOK = 0.60


def _client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)


def _key(pipeline_run_id: int | str) -> str:
    return f"pipeline:{pipeline_run_id}:cost"


def record_token_usage(
    pipeline_run_id: int | str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    model: str = "gpt-4o-mini",
    agent: str | None = None,
) -> dict[str, Any]:
    """
    Append an LLM usage log and update running totals for the pipeline run.
    Returns the updated cost summary.
    """
    settings = get_settings()
    in_rate = getattr(settings, "LLM_INPUT_USD_PER_MTOK", _DEFAULT_INPUT_USD_PER_MTOK)
    out_rate = getattr(settings, "LLM_OUTPUT_USD_PER_MTOK", _DEFAULT_OUTPUT_USD_PER_MTOK)

    delta_usd = (input_tokens / 1_000_000) * float(in_rate) + (
        output_tokens / 1_000_000
    ) * float(out_rate)

    entry = {
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "model": model,
        "agent": agent,
        "estimated_usd": round(delta_usd, 6),
    }

    client = _client()
    try:
        pipe = client.pipeline()
        pipe.hincrby(_key(pipeline_run_id), "input_tokens", int(input_tokens))
        pipe.hincrby(_key(pipeline_run_id), "output_tokens", int(output_tokens))
        pipe.hincrbyfloat(_key(pipeline_run_id), "estimated_usd", delta_usd)
        pipe.hincrby(_key(pipeline_run_id), "calls", 1)
        pipe.rpush(f"{_key(pipeline_run_id)}:events", json.dumps(entry))
        pipe.expire(_key(pipeline_run_id), 60 * 60 * 24 * 7)
        pipe.expire(f"{_key(pipeline_run_id)}:events", 60 * 60 * 24 * 7)
        pipe.execute()
    finally:
        client.close()

    return get_cost_summary(pipeline_run_id)


def get_cost_summary(pipeline_run_id: int | str) -> dict[str, Any]:
    client = _client()
    try:
        raw = client.hgetall(_key(pipeline_run_id))
    finally:
        client.close()

    if not raw:
        return {
            "pipeline_run_id": int(pipeline_run_id),
            "input_tokens": 0,
            "output_tokens": 0,
            "calls": 0,
            "estimated_usd": 0.0,
        }

    return {
        "pipeline_run_id": int(pipeline_run_id),
        "input_tokens": int(raw.get("input_tokens") or 0),
        "output_tokens": int(raw.get("output_tokens") or 0),
        "calls": int(raw.get("calls") or 0),
        "estimated_usd": round(float(raw.get("estimated_usd") or 0.0), 6),
    }


def cost_exceeds_ceiling(pipeline_run_id: int | str) -> bool:
    settings = get_settings()
    ceiling = float(settings.COST_CEILING_USD)
    if ceiling <= 0:
        return False
    return get_cost_summary(pipeline_run_id)["estimated_usd"] >= ceiling


def clear_cost(pipeline_run_id: int | str) -> None:
    client = _client()
    try:
        client.delete(_key(pipeline_run_id), f"{_key(pipeline_run_id)}:events")
    finally:
        client.close()
