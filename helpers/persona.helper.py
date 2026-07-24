"""Display-layer personas for agent progress events (SSE / narration)."""

from __future__ import annotations

from typing import Any

from config.constants import get_persona


def with_persona(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Attach a ``persona`` field derived from ``agent`` for pub/sub messages.

    Canonical ``agent`` remains unchanged. Does not write to the DB.
    If ``persona`` is already set, it is left alone (callers may override).
    """
    enriched = dict(payload)
    agent = enriched.get("agent")
    if agent is None:
        return enriched
    if "persona" not in enriched:
        enriched["persona"] = get_persona(str(agent))
    return enriched


def progress_event(
    agent: str,
    status: str,
    *,
    pipeline_run_id: int | str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build a status payload with both canonical agent key and persona."""
    payload: dict[str, Any] = {
        "agent": agent,
        "persona": get_persona(agent),
        "status": status,
        **extra,
    }
    if pipeline_run_id is not None:
        payload["pipeline_run_id"] = pipeline_run_id
    return payload
