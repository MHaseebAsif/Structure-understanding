from tortoise import fields
from tortoise.models import Model


class CrmContact(Model):
    """HubSpot contact mirrored into LeadForge for the tenant."""

    id = fields.IntField(pk=True)
    tenant = fields.ForeignKeyField(
        "models.Tenant",
        related_name="crm_contacts",
        on_delete=fields.CASCADE,
    )
    external_id = fields.CharField(max_length=64)
    email = fields.CharField(max_length=255, null=True)
    firstname = fields.CharField(max_length=255, null=True)
    lastname = fields.CharField(max_length=255, null=True)
    company = fields.CharField(max_length=255, null=True)
    website = fields.CharField(max_length=512, null=True)
    jobtitle = fields.CharField(max_length=255, null=True)
    raw_properties = fields.JSONField(null=True)
    synced_at = fields.DatetimeField(auto_now=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "crm_contacts"
        unique_together = (("tenant", "external_id"),)

    def __str__(self) -> str:
        return f"CrmContact(id={self.id}, external_id={self.external_id})"
