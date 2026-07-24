import os

import pytest
import pytest_asyncio
from tortoise import Tortoise

# docker-compose.test.yml ports (5433 / 6380) when LEADFORGE_TEST_COMPOSE=1.
# Otherwise use the local leadforge_test DB on the dev compose ports.
_USE_COMPOSE_TEST = os.environ.get("LEADFORGE_TEST_COMPOSE", "").lower() in {
    "1",
    "true",
    "yes",
}
# Always force host-published ports for pytest (never Docker DNS names like `db`).
if _USE_COMPOSE_TEST:
    os.environ["DATABASE_URL"] = (
        "postgres://leadforge:leadforge@localhost:5433/leadforge_integration"
    )
    os.environ["REDIS_URL"] = "redis://localhost:6380/0"
else:
    os.environ["DATABASE_URL"] = (
        "postgres://leadforge:leadforge@localhost:5432/leadforge_test"
    )
    os.environ["REDIS_URL"] = "redis://localhost:6379/0"

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ.setdefault("OPENAI_MODEL", "gpt-4o-mini")
os.environ.setdefault("SEARCH_API_KEY", "test")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("MAX_CONCURRENT_PIPELINE_RUNS", "5")
os.environ.setdefault("MAX_PIPELINE_RUNS_PER_DAY", "100")
os.environ.setdefault("COST_CEILING_USD", "25")
os.environ.setdefault("CRM_PROVIDER", "sandbox")
os.environ.setdefault("HUBSPOT_CLIENT_ID", "test-client-id")
os.environ.setdefault("HUBSPOT_CLIENT_SECRET", "test-client-secret")
os.environ.setdefault(
    "HUBSPOT_REDIRECT_URI", "http://localhost:8000/crm/hubspot/callback"
)
os.environ.setdefault("HUBSPOT_WEBHOOK_SECRET", "test-webhook-secret")
os.environ.setdefault("FRONTEND_URL", "http://localhost:3000")
os.environ.setdefault("ELEVENLABS_API_KEY", "")
os.environ.setdefault("ELEVENLABS_VOICE_ID", "")
os.environ.setdefault("SMTP_HOST", "")
os.environ.setdefault("OTP_TTL_MINUTES", "10")
os.environ.setdefault("OTP_MAX_ATTEMPTS", "5")
os.environ.setdefault("OTP_RESEND_COOLDOWN_SECONDS", "60")

from config.settings import get_settings  # noqa: E402

get_settings.cache_clear()


_LATEST_OTP_CODES: dict[str, str] = {}


def latest_otp_code(email: str) -> str:
    """Test helper — read the most recent OTP code "sent" to an email."""
    return _LATEST_OTP_CODES[email]


@pytest.fixture(autouse=True)
def _stub_otp_email(monkeypatch):
    """Never hit real SMTP in tests — stub the Celery task's .delay()."""
    import sys

    email_tasks = sys.modules.get("tasks.email_tasks")
    if email_tasks is None:
        import tasks  # noqa: F401 — registers tasks.email_tasks in sys.modules

        email_tasks = sys.modules["tasks.email_tasks"]

    sent: list[dict] = []
    _LATEST_OTP_CODES.clear()

    def _fake_delay(to, code, purpose):
        sent.append({"to": to, "code": code, "purpose": purpose})
        _LATEST_OTP_CODES[to] = code

    monkeypatch.setattr(email_tasks.send_otp_email, "delay", _fake_delay)
    yield sent


@pytest_asyncio.fixture
async def db():
    from config.database import build_tortoise_config, close_db

    get_settings.cache_clear()
    await Tortoise.init(config=build_tortoise_config())
    await Tortoise.generate_schemas(safe=True)

    conn = Tortoise.get_connection("default")
    # Additive column for Step 19 cost/failure reason (safe on existing DBs).
    await conn.execute_query(
        'ALTER TABLE "pipeline_runs" '
        'ADD COLUMN IF NOT EXISTS "failure_reason" VARCHAR(128)'
    )
    # Ensure CRM OAuth tables/columns exist (tests use generate_schemas + ALTER).
    await conn.execute_query(
        'ALTER TABLE "leads" '
        'ADD COLUMN IF NOT EXISTS "crm_external_id" VARCHAR(64)'
    )
    await conn.execute_query(
        'ALTER TABLE "users" '
        'ADD COLUMN IF NOT EXISTS "is_verified" BOOL NOT NULL DEFAULT FALSE'
    )
    await conn.execute_query(
        'ALTER TABLE "compass_command_logs" '
        'ADD COLUMN IF NOT EXISTS "announced_at" TIMESTAMPTZ'
    )
    for table in (
        "otp_codes",
        "crm_contacts",
        "crm_connections",
        "compass_command_logs",
        "leads",
        "agent_step_logs",
        "pipeline_runs",
        "users",
        "tenants",
        "enrichment_cache",
    ):
        await conn.execute_query(f'TRUNCATE TABLE "{table}" RESTART IDENTITY CASCADE')

    # Tenant IDs restart at 1; clear Redis counters tied to those ids.
    import redis

    r = redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)
    try:
        for pattern in (
            "tenant:*:pipeline:*",
            "pipeline:*:cost*",
            "crm:sandbox:*",
            "user:*:otp:*",
        ):
            for key in r.scan_iter(pattern):
                r.delete(key)
    finally:
        r.close()

    yield

    await close_db()


@pytest.fixture
def tenant_repo():
    from repositories import TenantRepository

    return TenantRepository()


@pytest.fixture
def user_repo():
    from repositories import UserRepository

    return UserRepository()


@pytest.fixture
def pipeline_run_repo():
    from repositories import PipelineRunRepository

    return PipelineRunRepository()


@pytest.fixture
def agent_step_log_repo():
    from repositories import AgentStepLogRepository

    return AgentStepLogRepository()


@pytest.fixture
def lead_repo():
    from repositories import LeadRepository

    return LeadRepository()


@pytest.fixture
def enrichment_cache_repo():
    from repositories import EnrichmentCacheRepository

    return EnrichmentCacheRepository()
