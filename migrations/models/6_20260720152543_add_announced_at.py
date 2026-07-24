from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "compass_command_logs" ADD "announced_at" TIMESTAMPTZ;
        COMMENT ON COLUMN "compass_command_logs"."status" IS 'RECEIVED: received\nACKNOWLEDGED: acknowledged\nDISPATCHED: dispatched\nIN_PROGRESS: in_progress\nAWAITING_CONFIRMATION: awaiting_confirmation\nAWAITING_CLARIFICATION: awaiting_clarification\nCOMPLETED: completed\nFAILED: failed\nUNRECOGNIZED: unrecognized';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "compass_command_logs" DROP COLUMN "announced_at";
        COMMENT ON COLUMN "compass_command_logs"."status" IS 'RECEIVED: received\nACKNOWLEDGED: acknowledged\nDISPATCHED: dispatched\nIN_PROGRESS: in_progress\nAWAITING_CONFIRMATION: awaiting_confirmation\nCOMPLETED: completed\nFAILED: failed\nUNRECOGNIZED: unrecognized';"""


MODELS_STATE = (
    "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"
    "40k1Apy7X8x+/B9jujRP"
)
