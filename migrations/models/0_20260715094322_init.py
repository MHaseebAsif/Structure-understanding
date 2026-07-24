from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "enrichment_cache" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "domain" VARCHAR(255) NOT NULL UNIQUE,
    "enrichment_data" JSONB NOT NULL,
    "cached_at" TIMESTAMPTZ NOT NULL,
    "expires_at" TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS "tenants" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "name" VARCHAR(255) NOT NULL,
    "api_key" VARCHAR(255) NOT NULL UNIQUE,
    "created_at" TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS "users" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "email" VARCHAR(255) NOT NULL,
    "hashed_password" VARCHAR(255) NOT NULL,
    "created_at" TIMESTAMPTZ NOT NULL,
    "tenant_id" INT NOT NULL REFERENCES "tenants" ("id") ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS "pipeline_runs" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "icp_input" JSONB NOT NULL,
    "status" VARCHAR(32) NOT NULL,
    "created_at" TIMESTAMPTZ NOT NULL,
    "completed_at" TIMESTAMPTZ,
    "tenant_id" INT NOT NULL REFERENCES "tenants" ("id") ON DELETE CASCADE,
    "user_id" INT NOT NULL REFERENCES "users" ("id") ON DELETE CASCADE
);
COMMENT ON COLUMN "pipeline_runs"."status" IS 'PENDING: pending\nDISCOVERY: discovery\nENRICHMENT: enrichment\nQUALIFICATION: qualification\nPERSONALIZATION: personalization\nOUTREACH: outreach\nCOMPLETED: completed\nFAILED: failed';
CREATE TABLE IF NOT EXISTS "agent_step_logs" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "agent_name" VARCHAR(64) NOT NULL,
    "status" VARCHAR(32) NOT NULL,
    "started_at" TIMESTAMPTZ,
    "completed_at" TIMESTAMPTZ,
    "output" JSONB,
    "error_message" TEXT,
    "pipeline_run_id" INT NOT NULL REFERENCES "pipeline_runs" ("id") ON DELETE CASCADE
);
COMMENT ON COLUMN "agent_step_logs"."status" IS 'PENDING: pending\nRUNNING: running\nDONE: done\nFAILED: failed';
CREATE TABLE IF NOT EXISTS "leads" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "company_name" VARCHAR(255) NOT NULL,
    "website" VARCHAR(512) NOT NULL,
    "tech_stack" JSONB NOT NULL,
    "recent_news" TEXT,
    "decision_maker" JSONB,
    "fit_score" INT,
    "flag" VARCHAR(16),
    "reasoning" TEXT,
    "opener_line" TEXT,
    "sequence" JSONB,
    "created_at" TIMESTAMPTZ NOT NULL,
    "pipeline_run_id" INT NOT NULL REFERENCES "pipeline_runs" ("id") ON DELETE CASCADE
);
COMMENT ON COLUMN "leads"."flag" IS 'GREEN: green\nYELLOW: yellow\nRED: red';
CREATE TABLE IF NOT EXISTS "aerich" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "version" VARCHAR(255) NOT NULL,
    "app" VARCHAR(100) NOT NULL,
    "content" JSONB NOT NULL
);"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        """


MODELS_STATE = (
    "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"
)
