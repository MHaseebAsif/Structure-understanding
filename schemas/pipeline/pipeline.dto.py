from pydantic import BaseModel, Field


class PipelineCreateRequest(BaseModel):
    industry: str = Field(min_length=1, max_length=255)
    company_size: str = Field(min_length=1, max_length=64)
    location: str = Field(min_length=1, max_length=255)
    keywords: list[str] = Field(default_factory=list)
    target_count: int = Field(ge=1, le=100)
    # Optional test/ops hook — discovery short-circuits to [] when true.
    force_empty_candidates: bool = False
