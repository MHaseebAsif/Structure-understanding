from tortoise import fields
from tortoise.models import Model


class OtpCode(Model):
    """One-time codes for signup verification, login 2FA, and password reset."""

    id = fields.IntField(pk=True)
    user = fields.ForeignKeyField(
        "models.User",
        related_name="otp_codes",
        on_delete=fields.CASCADE,
    )
    code_hash = fields.CharField(max_length=255)
    purpose = fields.CharField(max_length=32)
    expires_at = fields.DatetimeField()
    attempts = fields.IntField(default=0)
    consumed_at = fields.DatetimeField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "otp_codes"

    def __str__(self) -> str:
        return f"OtpCode(user_id={self.user_id}, purpose={self.purpose})"
