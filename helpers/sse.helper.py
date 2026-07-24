"""Redis pub/sub helpers for pipeline progress SSE streaming."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import redis

from config.constants import get_persona
from config.settings import get_settings

SSE_CLIENT_NAME_PREFIX = "leadforge-sse"
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def pipeline_channel(pipeline_run_id: int | str) -> str:
    return f"pipeline:{pipeline_run_id}"


def publish(pipeline_run_id: int | str, payload: dict[str, Any]) -> None:
    """Publish a progress event to ``pipeline:{pipeline_run_id}``."""
    # Display-layer persona only — never persisted on AgentStepLog.
    event = dict(payload)
    agent = event.get("agent")
    if agent is not None and "persona" not in event:
        event["persona"] = get_persona(str(agent))

    client = redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)
    try:
        client.publish(pipeline_channel(pipeline_run_id), json.dumps(event))
    finally:
        client.close()


def format_sse(data: str | dict[str, Any]) -> str:
    """Format a payload as a single Server-Sent Event frame."""
    if isinstance(data, dict):
        body = json.dumps(data, default=str)
    else:
        body = data
    return f"data: {body}\n\n"


def count_sse_redis_clients(marker: str | None = None) -> int:
    """Count Redis clients whose name includes the SSE marker (for tests)."""
    needle = marker or SSE_CLIENT_NAME_PREFIX
    client = redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)
    try:
        return sum(
            1 for entry in client.client_list() if needle in (entry.get("name") or "")
        )
    finally:
        client.close()


async def subscribe(
    pipeline_run_id: int | str,
    *,
    poll_timeout: float = 0.5,
    auto_close_statuses: frozenset[str] = _TERMINAL_STATUSES,
) -> AsyncIterator[str]:
    """
    Yield Redis pub/sub messages as SSE-formatted event frames.

    Cleans up the Redis subscription when the consumer disconnects or when a
    terminal status (completed/failed) is received.
    """
    settings = get_settings()
    client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    client_name = f"{SSE_CLIENT_NAME_PREFIX}:{pipeline_run_id}:{uuid4().hex[:8]}"
    try:
        client.client_setname(client_name)
    except redis.RedisError:
        pass

    channel = pipeline_channel(pipeline_run_id)
    pubsub = client.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(channel)

    try:
        while True:
            message = await asyncio.to_thread(
                pubsub.get_message,
                True,
                poll_timeout,
            )
            if message is None:
                # Yield control so disconnect/cancellation can interrupt.
                await asyncio.sleep(0)
                continue
            if message.get("type") != "message":
                continue

            raw = message.get("data")
            if not isinstance(raw, str):
                continue

            yield format_sse(raw)

            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue

            if (
                isinstance(payload, dict)
                and payload.get("status") in auto_close_statuses
            ):
                break
    finally:
        try:
            pubsub.unsubscribe(channel)
        except redis.RedisError:
            pass
        try:
            pubsub.close()
        except redis.RedisError:
            pass
        try:
            client.close()
        except redis.RedisError:
            pass
        try:
            client.connection_pool.disconnect()
        except redis.RedisError:
            pass
