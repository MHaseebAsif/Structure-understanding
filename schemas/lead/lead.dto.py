from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LeadDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pipeline_run_id: int
    company_name: str
    website: str
    tech_stack: list[Any] = Field(default_factory=list)
    recent_news: str | None = None
    decision_maker: dict[str, Any] | None = None
    contact_email: str | None = None
    fit_score: int | None = None
    flag: str | None = None
    reasoning: str | None = None
    opener_line: str | None = None
    sequence: list[Any] | dict[str, Any] | None = None
    outreach_status: str | None = None
    outreach_sent_at: datetime | None = None
    created_at: datetime | None = None


class LeadListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    company_name: str
    website: str
    fit_score: int | None = None
    flag: str | None = None
    opener_line: str | None = None
    contact_email: str | None = None
    outreach_status: str | None = None
