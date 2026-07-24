from tortoise import fields
from tortoise.models import Model

from config.constants import PipelineRunStatus


class PipelineRun(Model):
    id = fields.IntField(pk=True)
    tenant = fields.ForeignKeyField(
        "models.Tenant",
        related_name="pipeline_runs",
        on_delete=fields.CASCADE,
    )
    user = fields.ForeignKeyField(
        "models.User",
        related_name="pipeline_runs",
        on_delete=fields.CASCADE,
    )
    icp_input = fields.JSONField()
    status = fields.CharEnumField(
        PipelineRunStatus,
        max_length=32,
        default=PipelineRunStatus.PENDING,
    )
    failure_reason = fields.CharField(max_length=128, null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    completed_at = fields.DatetimeField(null=True)

    class Meta:
        table = "pipeline_runs"

    def __str__(self) -> str:
        return f"PipelineRun(id={self.id}, status={self.status})"
