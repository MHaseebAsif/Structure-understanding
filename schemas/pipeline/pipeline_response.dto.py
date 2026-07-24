from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AgentStepLogSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_name: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None


class LeadSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    company_name: str
    website: str
    fit_score: int | None = None
    flag: str | None = None
    contact_email: str | None = None
    outreach_status: str | None = None


class PipelineResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    icp_input: dict[str, Any]
    created_at: datetime
    completed_at: datetime | None = None


class PipelineDetailResponse(PipelineResponse):
    agent_steps: list[AgentStepLogSummary] = Field(default_factory=list)
    leads: list[LeadSummary] = Field(default_factory=list)
