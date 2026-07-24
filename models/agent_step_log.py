from tortoise import fields
from tortoise.models import Model

from config.constants import AgentStepStatus


class AgentStepLog(Model):
    id = fields.IntField(pk=True)
    pipeline_run = fields.ForeignKeyField(
        "models.PipelineRun",
        related_name="agent_step_logs",
        on_delete=fields.CASCADE,
    )
    agent_name = fields.CharField(max_length=64)
    status = fields.CharEnumField(
        AgentStepStatus,
        max_length=32,
        default=AgentStepStatus.PENDING,
    )
    started_at = fields.DatetimeField(null=True)
    completed_at = fields.DatetimeField(null=True)
    output = fields.JSONField(null=True)
    error_message = fields.TextField(null=True)

    class Meta:
        table = "agent_step_logs"

    def __str__(self) -> str:
        return f"AgentStepLog(id={self.id}, agent_name={self.agent_name})"
