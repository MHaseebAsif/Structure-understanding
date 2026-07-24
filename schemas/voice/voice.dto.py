from pydantic import BaseModel, Field


class VoiceIntentRequest(BaseModel):
    transcript: str = Field(min_length=1, max_length=8000)


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class VoiceIntentResponse(BaseModel):
    industry: str | None = None
    company_size: str | None = None
    location: str | None = None
    keywords: list[str] = Field(default_factory=list)
    target_count: int | None = Field(default=None, ge=1, le=100)
    confidence: float = Field(ge=0.0, le=1.0)
    missing_fields: list[str] = Field(default_factory=list)
    clarifying_question: str | None = None
