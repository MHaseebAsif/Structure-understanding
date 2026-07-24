from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "pipeline_runs" ADD COLUMN IF NOT EXISTS "failure_reason" VARCHAR(128);
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "pipeline_runs" DROP COLUMN IF EXISTS "failure_reason";
    """
