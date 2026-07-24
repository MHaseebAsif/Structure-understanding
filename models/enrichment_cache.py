from tortoise import fields
from tortoise.models import Model


class EnrichmentCache(Model):
    id = fields.IntField(pk=True)
    domain = fields.CharField(max_length=255, unique=True)
    enrichment_data = fields.JSONField()
    cached_at = fields.DatetimeField(auto_now_add=True)
    expires_at = fields.DatetimeField()

    class Meta:
        table = "enrichment_cache"

    def __str__(self) -> str:
        return f"EnrichmentCache(id={self.id}, domain={self.domain})"
