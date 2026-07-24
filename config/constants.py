"""Shared constants — pipeline/agent names and qualification thresholds."""

from enum import StrEnum


class PipelineStage(StrEnum):
    DISCOVERY = "discovery"
    ENRICHMENT = "enrichment"
    RELAY = "relay"
    QUALIFICATION = "qualification"
    PERSONALIZATION = "personalization"
    OUTREACH = "outreach"


class AgentName(StrEnum):
    DISCOVERY = "discovery"
    ENRICHMENT = "enrichment"
    RELAY = "relay"
    QUALIFICATION = "qualification"
    PERSONALIZATION = "personalization"
    OUTREACH = "outreach"


PIPELINE_STAGES: tuple[PipelineStage, ...] = (
    PipelineStage.DISCOVERY,
    PipelineStage.ENRICHMENT,
    PipelineStage.RELAY,
    PipelineStage.QUALIFICATION,
    PipelineStage.PERSONALIZATION,
    PipelineStage.OUTREACH,
)

AGENT_NAMES: tuple[AgentName, ...] = (
    AgentName.DISCOVERY,
    AgentName.ENRICHMENT,
    AgentName.RELAY,
    AgentName.QUALIFICATION,
    AgentName.PERSONALIZATION,
    AgentName.OUTREACH,
)

# Display personas for narration/SSE — never persisted as agent_name in DB.
AGENT_PERSONAS: dict[str, str] = {
    "discovery": "Scout",
    "enrichment": "Atlas",
    "relay": "Relay",
    "qualification": "Sage",
    "personalization": "Muse",
    "outreach": "Echo",
    "orchestrator": "Compass",
}

# Short, real descriptions of what each agent is assigned to do — backs the
# global Compass progress endpoint (GET /voice/compass/progress).
AGENT_TASK_DESCRIPTIONS: dict[str, str] = {
    "discovery": "Find matching companies",
    "enrichment": "Enrich company data",
    "relay": "Find real contact emails",
    "qualification": "Score fit against ICP",
    "personalization": "Write personalized openers",
    "outreach": "Draft outreach sequences and send on confirmation",
}

_UNKNOWN_PERSONA = "Agent"


def get_persona(agent_key: str) -> str:
    """Return the display persona for a canonical agent key (safe for unknowns)."""
    if not agent_key:
        return _UNKNOWN_PERSONA
    return AGENT_PERSONAS.get(agent_key, _UNKNOWN_PERSONA)


class FlagColor(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class PipelineRunStatus(StrEnum):
    PENDING = "pending"
    DISCOVERY = "discovery"
    ENRICHMENT = "enrichment"
    RELAY = "relay"
    QUALIFICATION = "qualification"
    PERSONALIZATION = "personalization"
    OUTREACH = "outreach"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentStepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class CompassCommandStatus(StrEnum):
    RECEIVED = "received"
    ACKNOWLEDGED = "acknowledged"
    DISPATCHED = "dispatched"
    IN_PROGRESS = "in_progress"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    COMPLETED = "completed"
    FAILED = "failed"
    UNRECOGNIZED = "unrecognized"


class OutreachStatus(StrEnum):
    DRAFTED = "drafted"
    SENT = "sent"
    SKIPPED_NO_EMAIL = "skipped_no_email"
    FAILED = "failed"


# Qualification score thresholds (inclusive lower bounds for band).
GREEN_THRESHOLD = 70
YELLOW_THRESHOLD = 40

# Weighted fit rubric (component scores are 0–100 before weighting).
QUALIFICATION_WEIGHTS: dict[str, float] = {
    "industry": 0.30,
    "size": 0.25,
    "signal": 0.25,
    "decision_maker": 0.20,
}

SCORING_FAILED_REASONING = "scoring failed, needs manual review"

# Personalization opener constraints.
OPENER_MAX_WORDS = 19  # strictly fewer than 20 words
# Voice intent extraction — below this, ask a clarifying question.
VOICE_CONFIDENCE_THRESHOLD = 0.6
VOICE_ICP_FIELDS: tuple[str, ...] = (
    "industry",
    "company_size",
    "location",
    "keywords",
    "target_count",
)

OPENER_BANNED_PHRASES: tuple[str, ...] = (
    "hope this finds you well",
    "hope you're doing well",
    "hope you are doing well",
    "just reaching out",
    "touching base",
    "circling back",
    "circle back",
    "i'd love to connect",
    "love to pick your brain",
    "synergies",
    "game changer",
    "as a fellow",
    "i came across your profile",
)


def score_to_flag(score: int | float) -> FlagColor:
    if score >= GREEN_THRESHOLD:
        return FlagColor.GREEN
    if score >= YELLOW_THRESHOLD:
        return FlagColor.YELLOW
    return FlagColor.RED


def weighted_fit_score(
    industry: float,
    size: float,
    signal: float,
    decision_maker: float,
) -> int:
    w = QUALIFICATION_WEIGHTS
    raw = (
        industry * w["industry"]
        + size * w["size"]
        + signal * w["signal"]
        + decision_maker * w["decision_maker"]
    )
    return int(round(max(0, min(100, raw))))
