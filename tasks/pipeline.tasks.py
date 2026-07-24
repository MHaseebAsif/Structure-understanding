"""Celery tasks — infra only; delegate to the service / agent graph layer."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

from config.database import close_db, init_db
from tasks.celery_app import celery_app


def _run_async(coro):
    """Run a coroutine from sync Celery context (worker or eager-in-ASGI)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # Eager mode inside FastAPI/pytest already has a loop — use a worker thread.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


@celery_app.task(name="pipeline.run_pipeline", bind=True)
def run_pipeline(self, pipeline_run_id: str) -> dict[str, int]:
    """Enqueue target: execute the agent graph for a pipeline run."""
    return _run_async(_execute(str(pipeline_run_id)))


async def _execute(pipeline_run_id: str) -> dict[str, int]:
    # Lazy import keeps Celery worker startup free of circular service ↔ task deps.
    from services.agents.graph import run_agent_graph
    from tortoise import Tortoise

    owned_connection = not Tortoise._inited
    if owned_connection:
        await init_db()
    try:
        await run_agent_graph(int(pipeline_run_id))
        return {"pipeline_run_id": int(pipeline_run_id)}
    finally:
        if owned_connection:
            await close_db()
