from tortoise import fields
from tortoise.models import Model


class CrmConnection(Model):
    """Per-tenant CRM OAuth credentials (HubSpot)."""

    id = fields.IntField(pk=True)
    tenant = fields.ForeignKeyField(
        "models.Tenant",
        related_name="crm_connections",
        on_delete=fields.CASCADE,
        unique=True,
    )
    provider = fields.CharField(max_length=32, default="hubspot")
    hub_id = fields.CharField(max_length=64, null=True)
    access_token = fields.TextField()
    refresh_token = fields.TextField(null=True)
    expires_at = fields.DatetimeField(null=True)
    scopes = fields.TextField(null=True)
    connected_by_user = fields.ForeignKeyField(
        "models.User",
        related_name="crm_connections",
        on_delete=fields.SET_NULL,
        null=True,
    )
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)

    class Meta:
        table = "crm_connections"

    def __str__(self) -> str:
        return f"CrmConnection(tenant_id={self.tenant_id}, provider={self.provider})"
