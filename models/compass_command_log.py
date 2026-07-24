from tortoise import fields
from tortoise.models import Model

from config.constants import CompassCommandStatus


class CompassCommandLog(Model):
    id = fields.IntField(pk=True)
    tenant = fields.ForeignKeyField(
        "models.Tenant",
        related_name="compass_commands",
        on_delete=fields.CASCADE,
    )
    user = fields.ForeignKeyField(
        "models.User",
        related_name="compass_commands",
        on_delete=fields.CASCADE,
    )
    transcript = fields.TextField()
    matched_capability = fields.CharField(max_length=64, null=True)
    status = fields.CharEnumField(
        CompassCommandStatus,
        max_length=32,
        default=CompassCommandStatus.RECEIVED,
    )
    # Ordered status transitions for audit / tests (display-layer history).
    status_history = fields.JSONField(default=list)
    # Set when status == AWAITING_CONFIRMATION; shape: {"action": str, "pipeline_run_id": int}
    pending_action = fields.JSONField(null=True)
    pipeline_run = fields.ForeignKeyField(
        "models.PipelineRun",
        related_name="compass_commands",
        on_delete=fields.SET_NULL,
        null=True,
    )
    created_at = fields.DatetimeField(auto_now_add=True)
    completed_at = fields.DatetimeField(null=True)
    # Set once a finished pipeline's outcome has actually been surfaced to the
    # user in some spoken_reply — lets Compass proactively catch the user up
    # on its own next turn instead of waiting to be asked "is it done yet".
    announced_at = fields.DatetimeField(null=True)

    class Meta:
        table = "compass_command_logs"

    def __str__(self) -> str:
        return (
            f"CompassCommandLog(id={self.id}, status={self.status}, "
            f"capability={self.matched_capability})"
        )
