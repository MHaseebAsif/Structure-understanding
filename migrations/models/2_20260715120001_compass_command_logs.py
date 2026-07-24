from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "compass_command_logs" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "transcript" TEXT NOT NULL,
            "matched_capability" VARCHAR(64),
            "status" VARCHAR(32) NOT NULL,
            "status_history" JSONB NOT NULL DEFAULT '[]',
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "completed_at" TIMESTAMPTZ,
            "tenant_id" INT NOT NULL REFERENCES "tenants" ("id") ON DELETE CASCADE,
            "user_id" INT NOT NULL REFERENCES "users" ("id") ON DELETE CASCADE,
            "pipeline_run_id" INT REFERENCES "pipeline_runs" ("id") ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS "idx_compass_cmd_tenant"
            ON "compass_command_logs" ("tenant_id");
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "compass_command_logs";
    """
