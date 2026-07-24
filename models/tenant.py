from tortoise import fields
from tortoise.models import Model


class Tenant(Model):
    id = fields.IntField(pk=True)
    name = fields.CharField(max_length=255)
    api_key = fields.CharField(max_length=255, unique=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "tenants"

    def __str__(self) -> str:
        return f"Tenant(id={self.id}, name={self.name})"
