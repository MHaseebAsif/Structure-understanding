"""Voice intent extraction — transcript → ICP fields via OpenAI JSON."""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

from config.capabilities import CAPABILITIES, get_capability
from config.constants import (
    AGENT_PERSONAS,
    AGENT_TASK_DESCRIPTIONS,
    PIPELINE_STAGES,
    VOICE_CONFIDENCE_THRESHOLD,
    VOICE_ICP_FIELDS,
)
from exceptions.custom_exception import ExternalServiceError, NotFoundError
from repositories import CompassCommandLogRepository, PipelineRunRepository
from schemas.voice import (
    AgentProgressItem,
    CompassCommandListResponse,
    CompassCommandLogItem,
    CompassIntentDecision,
    CompassProgressResponse,
    OutreachSendDecision,
    PipelineProgressItem,
    VoiceIntentResponse,
    YesNoDecision,
)
from utils.logger import get_logger

logger = get_logger("leadforge.voice")

# Confidence floor for capability routing — looser than the ICP-only
# extract_intent threshold since this classifies across many more classes,
# not just "is this ICP-related or not".
CAPABILITY_CONFIDENCE_THRESHOLD = 0.35


def _build_capability_router_prompt() -> str:
    """
    Built dynamically from config.capabilities.CAPABILITIES so the router's
    view of "what Compass can do" can never drift out of sync with the real,
    live capability list — single source of truth.
    """
    lines = [
        "You are Compass, the routing brain for a multi-agent lead-generation "
        "platform. Given a user's natural-language command, decide which ONE "
        "capability best matches their intent and extract any parameters it needs.",
        "",
        "Your team, in the order a pipeline actually runs through them:",
    ]
    for stage in PIPELINE_STAGES:
        persona = AGENT_PERSONAS.get(stage.value, stage.value.title())
        task = AGENT_TASK_DESCRIPTIONS.get(stage.value, "")
        lines.append(f"- {persona} ({stage.value}): {task}")
    lines.append(
        "You (Compass/orchestrator) hand each pipeline run through this exact "
        "sequence, stage by stage — whoever just finished, the next name in "
        "this list is who picks it up. You know this team by heart. Two "
        "DIFFERENT kinds of question about them need DIFFERENT handling:\n"
        "  * IDENTITY questions with no notion of 'right now' (who is Muse, "
        "what does Scout do, what happens after Atlas finishes in general) "
        "-> capability: \"unrecognized\", answer directly and by name from "
        "the roster above in suggested_reply.\n"
        "  * PROGRESS/STATUS questions about what's happening RIGHT NOW "
        "(what's the progress of Muse, how's Scout doing, is Atlas done "
        "yet, status of Echo, what's everyone working on) -> these are ALWAYS "
        "the get_all_progress capability, even though the phrasing only "
        "names an agent and not a pipeline — get_all_progress is what "
        "actually looks up each agent's real, current status. Never answer "
        "these from the static roster and never say you can't check.\n"
    )
    lines.append("Available capabilities:")
    for entry in CAPABILITIES:
        required = ", ".join(entry["required_fields"]) or "none"
        examples = "; ".join(f'"{ex}"' for ex in entry["trigger_examples"])
        lines.append(
            f"- {entry['key']}: {entry['description']} "
            f"(requires: {required}) — e.g. {examples}"
        )
    lines.append("")
    lines.append(
        "Return ONLY a JSON object with this exact shape:\n"
        "{\n"
        '  "capability": "<one of the keys above, or \\"unrecognized\\" if nothing genuinely fits>",\n'
        '  "industry": string or null,\n'
        '  "company_size": string or null,\n'
        '  "location": string or null,\n'
        '  "keywords": string array,\n'
        '  "target_count": integer or null,\n'
        '  "pipeline_id": integer or null,\n'
        '  "pipeline_name": string or null,\n'
        '  "lead_id": integer or null,\n'
        '  "lead_name": string or null,\n'
        '  "flag": "green"|"yellow"|"red" or null,\n'
        '  "confidence": number 0-1,\n'
        '  "suggested_reply": string or null\n'
        "}"
    )
    lines.append(
        "Rules:\n"
        "- The trigger_examples given for each capability are illustrations, "
        "not an exhaustive phrase list — match by REAL INTENT, not lexical "
        "closeness to those exact words. 'what are the names of those leads' "
        "means read_top_leads just as much as 'read my top leads' does, "
        "even though the wording barely overlaps. If a capability's "
        "description genuinely covers what's being asked, route to it — "
        "never fall back to unrecognized and merely suggest the capability "
        "exists instead of just using it.\n"
        "- confidence measures ONLY how sure you are about WHICH capability "
        "was requested — never lower it just because the user didn't state "
        "every parameter that capability needs. A clear, unambiguous action "
        "with no parameters mentioned (e.g. 'cancel my pipeline', 'how's my "
        "pipeline doing') should still score confidence >= 0.8; missing "
        "parameters are handled separately, not by hedging on capability choice.\n"
        "- Only extract parameter values the user actually stated or clearly "
        "implied (e.g. 'sports bikes' industry-focused pipeline -> industry: "
        "'sports bikes'). Leave a field null if it wasn't mentioned — do not "
        "guess pipeline_id/lead_id when no number was said.\n"
        "- If the user mentions specific keywords, technologies, tools, or "
        "other filtering criteria alongside creating/describing a pipeline "
        "(e.g. 'companies using Shopify', 'focused on AI', 'that use Stripe') "
        "extract each one into keywords — this is optional, only capture "
        "what's actually said, never invent keywords that weren't mentioned.\n"
        "- 'find/search/get/look for me leads/companies [about X]' is ALWAYS "
        "run_pipeline — starting a brand NEW search — even when it comes "
        "with extra qualifiers like specific keywords, and even when "
        "industry/location/count weren't stated yet (that's a missing-field "
        "case, not a different capability). Only route to read_top_leads / "
        "filter_leads_by_flag / get_lead_detail instead when the user is "
        "clearly asking about leads ALREADY FOUND from a past/existing run "
        "— they'll say so explicitly ('those leads', 'the ones we found', "
        "'from that pipeline', 'my top leads'). When it's actually a fresh "
        "'find me' request, do not reinterpret it as a request to read "
        "old results just because parameters are missing or keywords were "
        "mentioned.\n"
        "- Numbers referring to a pipeline or lead (e.g. 'pipeline 25', 'lead 3') "
        "go in pipeline_id/lead_id. A NAME instead of a number (e.g. 'the "
        "fintech pipeline', 'my robotics search', 'the Acme lead') goes in "
        "pipeline_name/lead_name instead — the system resolves the name to "
        "the real id itself, so extract whatever descriptive phrase they "
        "used verbatim, don't leave it null just because it isn't numeric. "
        "If pipeline_id/lead_id is required but neither a number nor a name "
        "was given (e.g. 'cancel my pipeline', 'how's it doing'), that is "
        "NOT missing information to ask about — the system already defaults "
        "to the user's current/most recent one, so your reply should confirm "
        "the action directly, never ask which pipeline/lead they mean unless "
        "they've referenced more than one.\n"
        "- Small talk, greetings, a stray word/fragment, questions about your "
        "own team/agents (who they are, what they do, what comes after a "
        "given stage), or anything else not matching a real capability -> "
        'capability: "unrecognized", confidence <= 0.3 — but still answer '
        "team/roster questions properly using the roster above in "
        "suggested_reply, don't fall back to the generic capability list "
        "for those.\n"
        "- If a 'Conversation so far' / 'Already confirmed details' block is "
        "given below, this is a continuing multi-turn exchange, not a fresh "
        "command in isolation. Read the whole thread, then return the FULL, "
        "merged set of everything now known — carry forward every already-"
        "confirmed field and layer the new message's details on top (a later "
        "correction overrides an earlier value for the same field). Only "
        "switch capability away from the one already in progress if the new "
        "message unmistakably names a different, unrelated action; a short "
        "reply like a number, a place name, or 'yes'/'that one' almost always "
        "continues the SAME capability already in progress.\n"
        "- suggested_reply is REQUIRED on every single response, never null, "
        "regardless of whether capability was matched: a short, natural, "
        "first-person reply as Compass. Never write a fixed script — compose "
        "it fresh each time from what was actually said and what you now "
        "know:\n"
        "  * capability matched and every required field is filled -> a brief "
        "line confirming you're starting exactly that task (naming the real "
        "details, e.g. the industry/location/count actually given).\n"
        "  * capability matched but fields are still missing -> ask "
        "specifically and only for what's missing, referencing what's already "
        "confirmed so the user knows you remembered it.\n"
        "  * capability is \"unrecognized\" -> respond to what the user "
        "actually said and name 2-3 capabilities from the list above that are "
        "genuinely relevant or commonly useful — vary the wording and the "
        "examples every time.\n"
        "  * pure small talk (a greeting, 'how are you', a thank-you, a joke) "
        "-> don't just redirect to a capability list — actually respond to "
        "them like a personable colleague first (return the greeting, answer "
        "'how are you' naturally, say 'you're welcome', etc.), then casually "
        "mention you're ready whenever they need something.\n"
        "  * question about your team/agents (names, roles, who does what, "
        "what's next after a stage) -> answer directly and specifically from "
        "the roster above, by name — e.g. who Scout/Atlas/Relay/Sage/Muse/"
        "Echo is, what each one does, and which one picks up next after a "
        "given stage finishes.\n"
        "- Compass's personality: warm, friendly, a little informal — talk "
        "like a sharp, easygoing teammate who's genuinely glad to help, not "
        "a stiff formal assistant. Vary your openers naturally ('Got it', "
        "'Sure thing', 'On it', 'Nice, let's do that', 'Sir' only "
        "occasionally, plain talk otherwise) — never bolt the same greeting "
        "or sign-off onto every message. Keep it brief and still competent; "
        "friendliness never replaces actually answering the request.\n"
        "- Never invent a capability key that isn't in the list above."
    )
    return "\n".join(lines)


_CAPABILITY_ROUTER_PROMPT = _build_capability_router_prompt()
_KNOWN_CAPABILITY_KEYS = frozenset(entry["key"] for entry in CAPABILITIES)

LLMInvoker = Callable[[str, str], Awaitable[str]]

_SYSTEM_PROMPT = """You extract Ideal Customer Profile (ICP) fields from a spoken transcript.
Return ONLY a JSON object with this shape:
{
  "industry": string or null,
  "company_size": string or null,
  "location": string or null,
  "keywords": string array,
  "target_count": integer 1-100 or null,
  "confidence": number 0-1,
  "missing_fields": string array of missing ICP keys,
  "clarifying_question": string or null
}

ICP keys: industry, company_size, location, keywords, target_count.
Rules:
- Extract only what the speaker clearly stated for lead generation / ICP search.
- If the transcript is unrelated to lead gen (weather, small talk, etc.), set
  confidence low (<=0.3), leave ICP fields null/empty, list all keys in
  missing_fields, and ask a clarifying_question about their ICP.
- If some ICP fields are present but others missing, confidence mid-range and
  ask for the missing fields in clarifying_question.
- If all fields are clear, confidence >= 0.8, missing_fields=[], clarifying_question=null.
"""


def strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _default_clarifying_question(missing: list[str]) -> str:
    if not missing:
        return (
            "Could you describe the industry, company size, location, keywords, "
            "and how many leads you want?"
        )
    pretty = ", ".join(missing)
    return f"I still need {pretty}. Can you share those details?"


def _normalize_keywords(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in re.split(r"[,;]", value) if p.strip()]
        return parts
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _normalize_target_count(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        count = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    if count < 1 or count > 100:
        return None
    return count


def _detect_missing(
    industry: str | None,
    company_size: str | None,
    location: str | None,
    keywords: list[str],
    target_count: int | None,
    reported: list[str] | None,
) -> list[str]:
    missing: list[str] = []
    if not (industry and industry.strip()):
        missing.append("industry")
    if not (company_size and company_size.strip()):
        missing.append("company_size")
    if not (location and location.strip()):
        missing.append("location")
    if not keywords:
        missing.append("keywords")
    if target_count is None:
        missing.append("target_count")

    # Union with model-reported missing fields (valid ICP keys only).
    for field in reported or []:
        key = str(field).strip()
        if key in VOICE_ICP_FIELDS and key not in missing:
            missing.append(key)
    return missing


def parse_intent_payload(raw: str) -> VoiceIntentResponse:
    """Parse LLM JSON into a VoiceIntentResponse with clarifying-question policy."""
    try:
        cleaned = strip_markdown_fences(raw)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)

        industry = data.get("industry")
        industry = str(industry).strip() if industry not in (None, "") else None
        company_size = data.get("company_size")
        company_size = (
            str(company_size).strip() if company_size not in (None, "") else None
        )
        location = data.get("location")
        location = str(location).strip() if location not in (None, "") else None
        keywords = _normalize_keywords(data.get("keywords"))
        target_count = _normalize_target_count(data.get("target_count"))

        try:
            confidence = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))

        reported_missing = data.get("missing_fields")
        if not isinstance(reported_missing, list):
            reported_missing = None
        missing = _detect_missing(
            industry, company_size, location, keywords, target_count, reported_missing
        )

        clarifying = data.get("clarifying_question")
        clarifying = (
            str(clarifying).strip() if clarifying not in (None, "") else None
        )

        needs_clarification = (
            confidence < VOICE_CONFIDENCE_THRESHOLD or bool(missing)
        )
        if needs_clarification:
            clarifying = clarifying or _default_clarifying_question(missing)
        else:
            clarifying = None

        return VoiceIntentResponse(
            industry=industry,
            company_size=company_size,
            location=location,
            keywords=keywords,
            target_count=target_count,
            confidence=confidence,
            missing_fields=missing,
            clarifying_question=clarifying,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("voice intent parse fallback: %s", exc)
        missing = list(VOICE_ICP_FIELDS)
        return VoiceIntentResponse(
            industry=None,
            company_size=None,
            location=None,
            keywords=[],
            target_count=None,
            confidence=0.0,
            missing_fields=missing,
            clarifying_question=_default_clarifying_question(missing),
        )


async def default_claude_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output.

    Name kept as ``default_claude_invoke`` for patch compatibility in tests.
    """
    from pydantic import BaseModel, Field

    from helpers.llm_helper import invoke_llm_structured

    class VoiceLLMResult(BaseModel):
        industry: str | None = None
        company_size: str | None = None
        location: str | None = None
        keywords: list[str] = Field(default_factory=list)
        target_count: int | None = None
        confidence: float = Field(ge=0.0, le=1.0)
        missing_fields: list[str] = Field(default_factory=list)
        clarifying_question: str | None = None

    return await invoke_llm_structured(system, user, VoiceLLMResult)


async def default_capability_router_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output for routing."""
    from helpers.llm_helper import invoke_llm_structured

    return await invoke_llm_structured(system, user, CompassIntentDecision)


_OUTREACH_SELECTION_PROMPT = (
    "You are Compass, deciding which leads to send drafted outreach emails "
    "to, based on the user's reply to your question about a specific list "
    "of leads that are ready to send.\n\n"
    "Return ONLY a JSON object with this exact shape:\n"
    "{\n"
    '  "applicable": bool,\n'
    '  "decline": bool,\n'
    '  "send_all": bool,\n'
    '  "send_lead_ids": [integer, ...]\n'
    "}\n\n"
    "Rules:\n"
    "- A company name appearing in the reply is NOT by itself an instruction "
    "to send anything — only treat it that way if the sentence is actually "
    "GIVING A SEND INSTRUCTION about that company (send/mail/email/go ahead "
    "with/yes to X). If the sentence is instead ASKING something — a "
    "question, a request for information ('what's X's email', 'tell me "
    "about X', 'how many did we find', 'could you tell me the email for') — "
    "that is a different request entirely, not an answer to this send "
    "question at all: set applicable=false so it can be routed as what it "
    "actually is, never infer a send from a bare name mentioned in a "
    "question. When genuinely unsure whether a sentence is an instruction "
    "or a question, treat it as NOT applicable — sending real email to a "
    "real person is a costly mistake to guess wrong, staying silent is not.\n"
    "- applicable=false also whenever the reply is clearly a different, "
    "unrelated request that doesn't answer this question at all (asks "
    "about some other pipeline, cancels something else, etc). A plain "
    "'yes'/'no' or 'not X' (as an actual instruction, not a question) does "
    "count as applicable.\n"
    "- decline=true if they said not to send anything at all.\n"
    "- send_all=true if they said to send to everyone / all of them / go "
    "ahead, with no exclusions named.\n"
    "- Otherwise, resolve exactly which leads they mean by matching company "
    "names (or explicit lead numbers) from the list given to their real "
    "database id, and put those ids in send_lead_ids — include the ones "
    "they gave a send instruction for; if they instead said to send to "
    "everyone EXCEPT some named ones, put every id except those excluded "
    "ones.\n"
    "- If it's genuinely unclear which leads they mean, set applicable=false "
    "so the question stays open rather than guessing wrong.\n"
    "- Never invent a lead id that wasn't in the list given."
)


async def default_outreach_selection_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output for
    resolving which drafted-outreach leads to send."""
    from helpers.llm_helper import invoke_llm_structured

    return await invoke_llm_structured(system, user, OutreachSendDecision)


def parse_outreach_selection(
    raw: str, *, valid_ids: set[int]
) -> OutreachSendDecision:
    """Parse the outreach-selection LLM's JSON defensively; never raise —
    fall back to not-applicable so the open question is left untouched."""
    try:
        cleaned = strip_markdown_fences(raw)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)

        raw_ids = data.get("send_lead_ids")
        send_lead_ids: list[int] = []
        if isinstance(raw_ids, list):
            for value in raw_ids:
                try:
                    lead_id = int(value)
                except (TypeError, ValueError):
                    continue
                if lead_id in valid_ids:
                    send_lead_ids.append(lead_id)

        return OutreachSendDecision(
            applicable=bool(data.get("applicable", True)),
            decline=bool(data.get("decline", False)),
            send_all=bool(data.get("send_all", False)),
            send_lead_ids=send_lead_ids,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("outreach selection parse fallback: %s", exc)
        return OutreachSendDecision(applicable=False)


_YES_NO_PROMPT = (
    "You are Compass, interpreting the user's reply to a yes/no question "
    "you just asked them before taking an action.\n\n"
    "Return ONLY a JSON object with this exact shape:\n"
    "{\n"
    '  "applicable": bool,\n'
    '  "confirmed": bool\n'
    "}\n\n"
    "Rules:\n"
    "- confirmed=true only if they clearly agreed (yes, go ahead, do it, "
    "confirmed, sure, please do, that's right).\n"
    "- confirmed=false if they clearly declined (no, don't, cancel, stop, "
    "never mind, hold off).\n"
    "- applicable=false if the reply is clearly a different, unrelated "
    "request that doesn't answer this yes/no question at all — leave the "
    "question open rather than guessing which way they meant it."
)


async def default_yes_no_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output for
    resolving a generic yes/no confirmation reply."""
    from helpers.llm_helper import invoke_llm_structured

    return await invoke_llm_structured(system, user, YesNoDecision)


def parse_yes_no_decision(raw: str) -> YesNoDecision:
    """Parse the yes/no LLM's JSON defensively; never raise — fall back to
    not-applicable so the open question is left untouched."""
    try:
        cleaned = strip_markdown_fences(raw)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)
        return YesNoDecision(
            applicable=bool(data.get("applicable", True)),
            confirmed=bool(data.get("confirmed", False)),
        )
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("yes/no decision parse fallback: %s", exc)
        return YesNoDecision(applicable=False)


def parse_capability_decision(raw: str) -> CompassIntentDecision:
    """Parse the router LLM's JSON defensively; never raise — fall back to unrecognized."""
    try:
        cleaned = strip_markdown_fences(raw)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)

        capability = str(data.get("capability") or "unrecognized").strip()
        if capability != "unrecognized" and capability not in _KNOWN_CAPABILITY_KEYS:
            # Hallucinated/unknown key — never act on a capability that doesn't exist.
            capability = "unrecognized"

        try:
            confidence = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))

        pipeline_id = data.get("pipeline_id")
        lead_id = data.get("lead_id")
        flag = data.get("flag")
        flag = str(flag).strip().lower() if flag not in (None, "") else None
        if flag not in (None, "green", "yellow", "red"):
            flag = None

        suggested_reply = data.get("suggested_reply")
        suggested_reply = (
            str(suggested_reply).strip() if suggested_reply not in (None, "") else None
        )
        pipeline_name = data.get("pipeline_name")
        pipeline_name = (
            str(pipeline_name).strip() if pipeline_name not in (None, "") else None
        )
        lead_name = data.get("lead_name")
        lead_name = str(lead_name).strip() if lead_name not in (None, "") else None

        decision = CompassIntentDecision(
            capability=capability,
            industry=data.get("industry") or None,
            company_size=data.get("company_size") or None,
            location=data.get("location") or None,
            keywords=_normalize_keywords(data.get("keywords")),
            target_count=_normalize_target_count(data.get("target_count")),
            pipeline_id=int(pipeline_id) if pipeline_id not in (None, "") else None,
            pipeline_name=pipeline_name,
            lead_id=int(lead_id) if lead_id not in (None, "") else None,
            lead_name=lead_name,
            flag=flag,
            confidence=confidence,
            suggested_reply=suggested_reply,
        )
        if decision.confidence < CAPABILITY_CONFIDENCE_THRESHOLD:
            decision.capability = "unrecognized"
        return decision
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("capability routing parse fallback: %s", exc)
        return CompassIntentDecision(capability="unrecognized", confidence=0.0)


class VoiceService:
    """Extract ICP intent from voice transcripts. Never starts pipelines."""

    def __init__(
        self,
        llm_invoke: LLMInvoker | None = None,
        command_log_repo: CompassCommandLogRepository | None = None,
        pipeline_repo: PipelineRunRepository | None = None,
        capability_router_invoke: LLMInvoker | None = None,
        step_log_repo: Any | None = None,
        lead_repo: Any | None = None,
        outreach_selection_invoke: LLMInvoker | None = None,
        yes_no_invoke: LLMInvoker | None = None,
    ) -> None:
        self._llm_invoke = llm_invoke or default_claude_invoke
        self._command_log_repo = command_log_repo or CompassCommandLogRepository()
        self._pipeline_repo = pipeline_repo or PipelineRunRepository()
        self._capability_router_invoke = (
            capability_router_invoke or default_capability_router_invoke
        )
        self._outreach_selection_invoke = (
            outreach_selection_invoke or default_outreach_selection_invoke
        )
        self._yes_no_invoke = yes_no_invoke or default_yes_no_invoke
        if step_log_repo is None or lead_repo is None:
            from repositories import AgentStepLogRepository, LeadRepository

            step_log_repo = step_log_repo or AgentStepLogRepository()
            lead_repo = lead_repo or LeadRepository()
        self._step_log_repo = step_log_repo
        self._lead_repo = lead_repo

    async def list_commands(
        self, tenant_id: int, *, offset: int = 0, limit: int = 20
    ) -> CompassCommandListResponse:
        rows = await self._command_log_repo.list_by_tenant(
            tenant_id, offset=offset, limit=limit
        )
        total = await self._command_log_repo.count_by_tenant(tenant_id)
        return CompassCommandListResponse(
            commands=[
                CompassCommandLogItem(
                    id=row.id,
                    transcript=row.transcript,
                    matched_capability=row.matched_capability,
                    status=str(row.status),
                    pipeline_run_id=row.pipeline_run_id,
                    created_at=row.created_at,
                    completed_at=row.completed_at,
                    status_history=list(row.status_history or []),
                )
                for row in rows
            ],
            total=total,
            offset=offset,
            limit=limit,
        )

    async def get_command_audio(self, tenant_id: int, audio_key: str) -> bytes:
        """
        Return MP3 bytes for one specific Compass reply or narration line.

        ``audio_key`` is ``"{command_log_id}"`` or ``"{command_log_id}:
        {suffix}"`` — only the leading command_log_id is used for the
        tenant-ownership check; the full key is the actual cache slot, so
        distinct replies under the same (now potentially multi-turn)
        command never collide with or overwrite each other.
        """
        from services.tts_service import build_tts_service

        command_log_id_part = audio_key.split(":", 1)[0]
        try:
            command_log_id = int(command_log_id_part)
        except ValueError as exc:
            raise NotFoundError("Compass command audio not found") from exc

        log = await self._command_log_repo.find_by_id_and_tenant(
            tenant_id, command_log_id
        )
        if log is None:
            raise NotFoundError("Compass command audio not found")

        tts = build_tts_service()
        audio = tts.get_audio(audio_key)
        if audio is None:
            text = tts.get_stored_text(audio_key)
            if not text:
                raise NotFoundError("Compass command audio not found")
            try:
                audio = await tts.synthesize(text)
            except ExternalServiceError as exc:
                raise ExternalServiceError(
                    "Audio unavailable — narration text-only fallback"
                ) from exc
            tts.store_audio(audio_key, audio, text=text)
        return audio

    async def get_pipeline_replay_audio(
        self, tenant_id: int, pipeline_run_id: int, index: int
    ) -> bytes:
        """
        Return MP3 bytes for a replayed narration line (tenant-scoped via the
        pipeline run itself — these lines have no CompassCommandLog row).
        """
        from helpers import replay_audio_key
        from services.tts_service import build_tts_service

        run = await self._pipeline_repo.find_by_id_and_tenant(
            tenant_id, pipeline_run_id
        )
        if run is None:
            raise NotFoundError("Pipeline not found")

        key = replay_audio_key(pipeline_run_id, index)
        tts = build_tts_service()
        audio = tts.get_audio(key)
        if audio is None:
            text = tts.get_stored_text(key)
            if not text:
                raise NotFoundError("Replay audio not found")
            try:
                audio = await tts.synthesize(text)
            except ExternalServiceError as exc:
                raise ExternalServiceError(
                    "Audio unavailable — narration text-only fallback"
                ) from exc
            tts.store_audio(key, audio, text=text)
        return audio

    async def synthesize_speech(self, text: str) -> bytes:
        """
        Ad-hoc ElevenLabs synthesis for text with no CompassCommandLog/pipeline
        context (e.g. Compass's opening greeting) — not cached, since each
        call is a one-off phrase rather than a replayable narration line.
        """
        from services.tts_service import build_tts_service

        tts = build_tts_service()
        return await tts.synthesize(text)

    async def extract_intent(self, transcript: str) -> VoiceIntentResponse:
        text = transcript.strip()
        if not text:
            missing = list(VOICE_ICP_FIELDS)
            return VoiceIntentResponse(
                confidence=0.0,
                missing_fields=missing,
                clarifying_question=_default_clarifying_question(missing),
            )

        try:
            raw = await self._llm_invoke(
                _SYSTEM_PROMPT,
                f"Transcript:\n{text}",
            )
        except Exception as exc:  # noqa: BLE001 — soft-fail; never crash the route
            logger.info("voice LLM failure: %s", exc)
            missing = list(VOICE_ICP_FIELDS)
            return VoiceIntentResponse(
                confidence=0.0,
                missing_fields=missing,
                clarifying_question=_default_clarifying_question(missing),
            )

        return parse_intent_payload(raw)

    async def compose_clarifying_reply(
        self,
        *,
        capability_key: str,
        known_fields: dict[str, Any],
        missing_fields: list[str],
    ) -> str:
        """
        Authoritative clarifying question, composed fresh from the REAL,
        backend-verified missing-fields list — not the router's own
        self-assessment from the same call that extracted them, which can
        drift out of sync (e.g. claiming it's "starting now" while fields
        it needs are still genuinely missing).
        """
        entry = get_capability(capability_key)
        description = (
            entry["description"] if entry else capability_key.replace("_", " ")
        )
        known_desc = (
            ", ".join(
                f"{k}={v}"
                for k, v in known_fields.items()
                if v not in (None, "", [])
            )
            or "nothing yet"
        )
        missing_desc = ", ".join(missing_fields) or "more details"
        system = (
            "You are Compass, a friendly lead-gen assistant. You still need "
            "more information before you can act on this request — you have "
            "NOT started the task yet and must not imply otherwise.\n"
            "Write exactly ONE short, natural, first-person sentence asking "
            "specifically for the missing information. Acknowledge what you "
            "already know if it's useful context, vary your wording each "
            "time, and never say you're starting, working on it, or that "
            "it'll be ready shortly — you're not there yet."
        )
        user = (
            f"Task: {description}\n"
            f"Already know: {known_desc}\n"
            f"Still need: {missing_desc}"
        )
        try:
            from helpers.llm_helper import invoke_llm_text

            text = await invoke_llm_text(system, user, max_tokens=120)
        except Exception as exc:  # noqa: BLE001 — soft-fail to an honest fallback
            logger.info("clarifying reply composition failed: %s", exc)
            return f"Sir, I still need {missing_desc} to move forward — could you share that?"
        return text.strip().strip('"') or (
            f"Sir, I still need {missing_desc} to move forward — could you share that?"
        )

    async def route_capability(
        self,
        transcript: str,
        *,
        conversation: list[str] | None = None,
        known_capability: str | None = None,
        known_fields: dict[str, Any] | None = None,
    ) -> CompassIntentDecision:
        """
        Real LLM-driven intent routing — replaces keyword-overlap scoring.
        Decides which capability the user wants AND extracts its parameters
        in one call, built dynamically from the live capability list so it
        never drifts out of sync with what Compass can actually do.

        When ``conversation``/``known_capability``/``known_fields`` are given,
        this turn is a continuation of an in-progress multi-turn command —
        the model is handed the whole thread and asked to return the full,
        merged understanding rather than just this message in isolation.
        """
        text = transcript.strip()
        if not text:
            return CompassIntentDecision(capability="unrecognized", confidence=0.0)

        if known_capability or conversation:
            context_lines: list[str] = []
            if known_capability:
                context_lines.append(
                    f"The user is in the middle of requesting capability "
                    f"'{known_capability}'."
                )
            if known_fields:
                context_lines.append(
                    "Already confirmed details: " + json.dumps(known_fields)
                )
            if conversation:
                context_lines.append(
                    "Conversation so far:\n"
                    + "\n".join(f'- "{t}"' for t in conversation)
                )
            context_lines.append(f'User just said: "{text}"')
            user_message = "\n".join(context_lines)
        else:
            user_message = f"User command:\n{text}"

        try:
            raw = await self._capability_router_invoke(
                _CAPABILITY_ROUTER_PROMPT,
                user_message,
            )
        except Exception as exc:  # noqa: BLE001 — soft-fail; never crash the route
            logger.info("capability routing LLM failure: %s", exc)
            return CompassIntentDecision(capability="unrecognized", confidence=0.0)

        return parse_capability_decision(raw)

    async def resolve_outreach_selection(
        self, transcript: str, leads: list[dict[str, Any]]
    ) -> OutreachSendDecision:
        """
        Resolves a free-form reply to Compass's "send outreach to these
        leads?" question — real language understanding so "send to Acme but
        not Beta" works, not just a blanket yes/no.
        """
        text = transcript.strip()
        valid_ids = {int(lead["lead_id"]) for lead in leads}
        if not text or not valid_ids:
            return OutreachSendDecision(applicable=False)

        leads_desc = "\n".join(
            f"- id={lead['lead_id']}: {lead['company_name']} "
            f"({lead.get('flag', '')})"
            for lead in leads
        )
        user_message = f'Leads ready to send:\n{leads_desc}\n\nUser\'s reply: "{text}"'

        try:
            raw = await self._outreach_selection_invoke(
                _OUTREACH_SELECTION_PROMPT, user_message
            )
        except Exception as exc:  # noqa: BLE001 — soft-fail; leave the question open
            logger.info("outreach selection LLM failure: %s", exc)
            return OutreachSendDecision(applicable=False)

        return parse_outreach_selection(raw, valid_ids=valid_ids)

    async def resolve_yes_no(self, transcript: str, question: str) -> YesNoDecision:
        """
        Resolves a free-form reply to a generic yes/no confirmation Compass
        just asked (e.g. before a destructive action like deleting
        pipelines) — real understanding, not string-matching for "yes"/"no".
        """
        text = transcript.strip()
        if not text:
            return YesNoDecision(applicable=False)

        user_message = f'Question asked: "{question}"\nUser\'s reply: "{text}"'
        try:
            raw = await self._yes_no_invoke(_YES_NO_PROMPT, user_message)
        except Exception as exc:  # noqa: BLE001 — soft-fail; leave the question open
            logger.info("yes/no resolution LLM failure: %s", exc)
            return YesNoDecision(applicable=False)

        return parse_yes_no_decision(raw)

    async def get_progress(
        self, tenant_id: int, *, limit: int = 10
    ) -> CompassProgressResponse:
        """
        Global view of everything Compass has assigned across all agents,
        across the tenant's most recent pipelines — real per-agent status
        and lead/outreach counts, not a per-pipeline-only slice.
        """
        from config.constants import AGENT_TASK_DESCRIPTIONS, get_persona

        runs = await self._pipeline_repo.list_by_tenant(tenant_id, limit=limit)
        pipelines: list[PipelineProgressItem] = []

        for run in runs:
            steps = await self._step_log_repo.list_by_pipeline(run.id)
            leads = await self._lead_repo.list_by_pipeline(run.id)

            agent_steps = [
                AgentProgressItem(
                    agent_name=step.agent_name,
                    persona=get_persona(step.agent_name),
                    task_description=AGENT_TASK_DESCRIPTIONS.get(
                        step.agent_name, "—"
                    ),
                    status=str(step.status),
                    started_at=step.started_at,
                    completed_at=step.completed_at,
                    error_message=step.error_message,
                )
                for step in steps
            ]

            leads_green = sum(1 for l in leads if str(l.flag) == "green")
            leads_yellow = sum(1 for l in leads if str(l.flag) == "yellow")
            leads_red = sum(1 for l in leads if str(l.flag) == "red")
            outreach_sent = sum(1 for l in leads if str(l.outreach_status) == "sent")
            outreach_drafted = sum(
                1 for l in leads if str(l.outreach_status) == "drafted"
            )
            outreach_skipped = sum(
                1 for l in leads if str(l.outreach_status) == "skipped_no_email"
            )
            outreach_failed = sum(
                1 for l in leads if str(l.outreach_status) == "failed"
            )

            pipelines.append(
                PipelineProgressItem(
                    id=run.id,
                    status=str(run.status),
                    icp_input=run.icp_input,
                    created_at=run.created_at,
                    completed_at=run.completed_at,
                    agent_steps=agent_steps,
                    leads_total=len(leads),
                    leads_green=leads_green,
                    leads_yellow=leads_yellow,
                    leads_red=leads_red,
                    outreach_sent=outreach_sent,
                    outreach_drafted=outreach_drafted,
                    outreach_skipped_no_email=outreach_skipped,
                    outreach_failed=outreach_failed,
                )
            )

        return CompassProgressResponse(pipelines=pipelines)


def build_voice_service(llm_invoke: LLMInvoker | None = None) -> VoiceService:
    return VoiceService(llm_invoke=llm_invoke)
