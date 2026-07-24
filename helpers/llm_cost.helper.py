"""Wrap LLM invokers with token logging and cost-ceiling checks."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from exceptions.custom_exception import CostCeilingExceededError
from helpers.cost_tracker_helper import cost_exceeds_ceiling, record_token_usage

LLMInvoker = Callable[[str, str], Awaitable[str]]


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars/token) when provider usage is unavailable."""
    return max(1, len(text) // 4)


def make_cost_aware_llm_invoke(
    pipeline_run_id: int,
    base_invoke: LLMInvoker,
    *,
    agent: str | None = None,
) -> LLMInvoker:
    async def _invoke(system: str, user: str) -> str:
        if cost_exceeds_ceiling(pipeline_run_id):
            raise CostCeilingExceededError("cost_ceiling_exceeded")

        result = await base_invoke(system, user)

        # Prefer structured usage if the invoke attached it on the result object;
        # otherwise estimate from prompt/response size for a non-zero running total.
        input_tokens = estimate_tokens(system) + estimate_tokens(user)
        output_tokens = estimate_tokens(result)
        if hasattr(result, "usage_metadata"):
            meta = getattr(result, "usage_metadata") or {}
            input_tokens = int(meta.get("input_tokens") or input_tokens)
            output_tokens = int(meta.get("output_tokens") or output_tokens)

        record_token_usage(
            pipeline_run_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            agent=agent,
        )
        if cost_exceeds_ceiling(pipeline_run_id):
            raise CostCeilingExceededError("cost_ceiling_exceeded")
        return result

    return _invoke
