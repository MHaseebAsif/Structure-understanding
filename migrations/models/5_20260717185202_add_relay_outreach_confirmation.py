from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "compass_command_logs" ADD "pending_action" JSONB;
        COMMENT ON COLUMN "compass_command_logs"."status" IS 'RECEIVED: received\nACKNOWLEDGED: acknowledged\nDISPATCHED: dispatched\nIN_PROGRESS: in_progress\nAWAITING_CONFIRMATION: awaiting_confirmation\nCOMPLETED: completed\nFAILED: failed\nUNRECOGNIZED: unrecognized';
        ALTER TABLE "leads" ADD "contact_email" VARCHAR(255);
        ALTER TABLE "leads" ADD "outreach_status" VARCHAR(16) NOT NULL DEFAULT 'drafted';
        ALTER TABLE "leads" ADD "outreach_sent_at" TIMESTAMPTZ;
        COMMENT ON COLUMN "pipeline_runs"."status" IS 'PENDING: pending\nDISCOVERY: discovery\nENRICHMENT: enrichment\nRELAY: relay\nQUALIFICATION: qualification\nPERSONALIZATION: personalization\nOUTREACH: outreach\nCOMPLETED: completed\nFAILED: failed\nCANCELLED: cancelled';
        COMMENT ON COLUMN leads."outreach_status" IS 'DRAFTED: drafted\nSENT: sent\nSKIPPED_NO_EMAIL: skipped_no_email\nFAILED: failed';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "leads" DROP COLUMN "contact_email";
        ALTER TABLE "leads" DROP COLUMN "outreach_status";
        ALTER TABLE "leads" DROP COLUMN "outreach_sent_at";
        COMMENT ON COLUMN "pipeline_runs"."status" IS 'PENDING: pending\nDISCOVERY: discovery\nENRICHMENT: enrichment\nQUALIFICATION: qualification\nPERSONALIZATION: personalization\nOUTREACH: outreach\nCOMPLETED: completed\nFAILED: failed\nCANCELLED: cancelled';
        ALTER TABLE "compass_command_logs" DROP COLUMN "pending_action";
        COMMENT ON COLUMN "compass_command_logs"."status" IS 'RECEIVED: received\nACKNOWLEDGED: acknowledged\nDISPATCHED: dispatched\nIN_PROGRESS: in_progress\nCOMPLETED: completed\nFAILED: failed\nUNRECOGNIZED: unrecognized';"""


MODELS_STATE = (
    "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"
)
