from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "crm_connections" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "provider" VARCHAR(32) NOT NULL DEFAULT 'hubspot',
            "hub_id" VARCHAR(64),
            "access_token" TEXT NOT NULL,
            "refresh_token" TEXT,
            "expires_at" TIMESTAMPTZ,
            "scopes" TEXT,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "tenant_id" INT NOT NULL UNIQUE REFERENCES "tenants" ("id") ON DELETE CASCADE,
            "connected_by_user_id" INT REFERENCES "users" ("id") ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS "idx_crm_connections_hub_id"
            ON "crm_connections" ("hub_id");

        CREATE TABLE IF NOT EXISTS "crm_contacts" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "external_id" VARCHAR(64) NOT NULL,
            "email" VARCHAR(255),
            "firstname" VARCHAR(255),
            "lastname" VARCHAR(255),
            "company" VARCHAR(255),
            "website" VARCHAR(512),
            "jobtitle" VARCHAR(255),
            "raw_properties" JSONB,
            "synced_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "tenant_id" INT NOT NULL REFERENCES "tenants" ("id") ON DELETE CASCADE,
            CONSTRAINT "uid_crm_contacts_tenant_external"
                UNIQUE ("tenant_id", "external_id")
        );
        CREATE INDEX IF NOT EXISTS "idx_crm_contacts_tenant"
            ON "crm_contacts" ("tenant_id");

        ALTER TABLE "leads"
            ADD COLUMN IF NOT EXISTS "crm_external_id" VARCHAR(64);
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "leads" DROP COLUMN IF EXISTS "crm_external_id";
        DROP TABLE IF EXISTS "crm_contacts";
        DROP TABLE IF EXISTS "crm_connections";
    """
