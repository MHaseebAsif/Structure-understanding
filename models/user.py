from tortoise import fields
from tortoise.models import Model


class User(Model):
    id = fields.IntField(pk=True)
    tenant = fields.ForeignKeyField(
        "models.Tenant",
        related_name="users",
        on_delete=fields.CASCADE,
    )
    email = fields.CharField(max_length=255)
    hashed_password = fields.CharField(max_length=255)
    is_verified = fields.BooleanField(default=False)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "users"

    def __str__(self) -> str:
        return f"User(id={self.id}, email={self.email})"
