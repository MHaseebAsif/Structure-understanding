from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "users"
            ADD COLUMN IF NOT EXISTS "is_verified" BOOL NOT NULL DEFAULT FALSE;

        CREATE TABLE IF NOT EXISTS "otp_codes" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "code_hash" VARCHAR(255) NOT NULL,
            "purpose" VARCHAR(32) NOT NULL,
            "expires_at" TIMESTAMPTZ NOT NULL,
            "attempts" INT NOT NULL DEFAULT 0,
            "consumed_at" TIMESTAMPTZ,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "user_id" INT NOT NULL REFERENCES "users" ("id") ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS "idx_otp_codes_user_id"
            ON "otp_codes" ("user_id");
        CREATE INDEX IF NOT EXISTS "idx_otp_codes_user_purpose"
            ON "otp_codes" ("user_id", "purpose");
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "otp_codes";
        ALTER TABLE "users" DROP COLUMN IF EXISTS "is_verified";
    """
