from tortoise import fields
from tortoise.models import Model

from config.constants import FlagColor, OutreachStatus


class Lead(Model):
    id = fields.IntField(pk=True)
    pipeline_run = fields.ForeignKeyField(
        "models.PipelineRun",
        related_name="leads",
        on_delete=fields.CASCADE,
    )
    company_name = fields.CharField(max_length=255)
    website = fields.CharField(max_length=512)
    tech_stack = fields.JSONField()
    recent_news = fields.TextField(null=True)
    decision_maker = fields.JSONField(null=True)
    contact_email = fields.CharField(max_length=255, null=True)
    fit_score = fields.IntField(null=True)
    flag = fields.CharEnumField(FlagColor, max_length=16, null=True)
    reasoning = fields.TextField(null=True)
    opener_line = fields.TextField(null=True)
    sequence = fields.JSONField(null=True)
    outreach_status = fields.CharEnumField(
        OutreachStatus, max_length=16, default=OutreachStatus.DRAFTED
    )
    outreach_sent_at = fields.DatetimeField(null=True)
    crm_external_id = fields.CharField(max_length=64, null=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "leads"

    def __str__(self) -> str:
        return f"Lead(id={self.id}, company_name={self.company_name})"
