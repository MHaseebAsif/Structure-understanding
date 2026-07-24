from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CompassCommandRequest(BaseModel):
    transcript: str = Field(min_length=1, max_length=8000)


class CompassCommandResponse(BaseModel):
    spoken_reply: str
    status: str
    pipeline_run_id: str | None = None
    command_id: int | None = None
    audio_id: str | None = None


class CompassCommandLogItem(BaseModel):
    """Audit-trail row for GET /voice/commands."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    transcript: str
    matched_capability: str | None = None
    status: str
    pipeline_run_id: int | None = None
    created_at: datetime
    completed_at: datetime | None = None
    status_history: list[Any] = Field(default_factory=list)


class CompassCommandListResponse(BaseModel):
    commands: list[CompassCommandLogItem]
    total: int
    offset: int
    limit: int


class CompassIntentDecision(BaseModel):
    """LLM-driven capability routing decision — replaces keyword scoring."""

    capability: str
    industry: str | None = None
    company_size: str | None = None
    location: str | None = None
    keywords: list[str] = Field(default_factory=list)
    target_count: int | None = None
    pipeline_id: int | None = None
    pipeline_name: str | None = None
    lead_id: int | None = None
    lead_name: str | None = None
    flag: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    suggested_reply: str | None = None


class AgentProgressItem(BaseModel):
    agent_name: str
    persona: str
    task_description: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None


class PipelineProgressItem(BaseModel):
    id: int
    status: str
    icp_input: dict[str, Any]
    created_at: datetime
    completed_at: datetime | None = None
    agent_steps: list[AgentProgressItem] = Field(default_factory=list)
    leads_total: int = 0
    leads_green: int = 0
    leads_yellow: int = 0
    leads_red: int = 0
    outreach_sent: int = 0
    outreach_drafted: int = 0
    outreach_skipped_no_email: int = 0
    outreach_failed: int = 0


class CompassProgressResponse(BaseModel):
    pipelines: list[PipelineProgressItem] = Field(default_factory=list)


class OutreachSendDecision(BaseModel):
    """LLM decision on which drafted-outreach leads to send, resolved from
    the user's free-form reply to Compass's send confirmation question."""

    applicable: bool = True
    decline: bool = False
    send_all: bool = False
    send_lead_ids: list[int] = Field(default_factory=list)


class YesNoDecision(BaseModel):
    """LLM decision resolving a free-form reply to a generic yes/no
    confirmation Compass just asked (e.g. before a destructive action)."""

    applicable: bool = True
    confirmed: bool = False
