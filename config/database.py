"""Tortoise ORM connection lifecycle, driven by DATABASE_URL from settings."""

from tortoise import Tortoise

from config.settings import get_settings


def _database_url() -> str:
    """Return a Tortoise-compatible Postgres URL (postgres://…)."""
    url = get_settings().DATABASE_URL.strip()
    if url.startswith("postgresql://"):
        return "postgres://" + url[len("postgresql://") :]
    return url


# Aerich imports this dict directly (`aerich init -t config.database.TORTOISE_ORM`),
# so the connection URL must be resolved at import time.
TORTOISE_ORM: dict = {
    "connections": {"default": _database_url()},
    "apps": {
        "models": {
            "models": ["models", "aerich.models"],
            "default_connection": "default",
        }
    },
    "use_tz": True,
    "timezone": "UTC",
}


def build_tortoise_config() -> dict:
    TORTOISE_ORM["connections"]["default"] = _database_url()
    return {
        "connections": TORTOISE_ORM["connections"],
        "apps": TORTOISE_ORM["apps"],
        "use_tz": TORTOISE_ORM["use_tz"],
        "timezone": TORTOISE_ORM["timezone"],
    }


async def init_db(*, generate_schemas: bool = False) -> None:
    # Tortoise 1.1+ scopes connections to TortoiseContext by default; enable the
    # global fallback so FastAPI request handlers and Celery workers can query.
    await Tortoise.init(
        config=build_tortoise_config(),
        _enable_global_fallback=True,
    )
    if generate_schemas:
        await Tortoise.generate_schemas()


async def close_db() -> None:
    await Tortoise.close_connections()


async def check_db_connection() -> bool:
    """Ping Postgres via Tortoise; raises on failure."""
    conn = Tortoise.get_connection("default")
    await conn.execute_query("SELECT 1")
    return True
