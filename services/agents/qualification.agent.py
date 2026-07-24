"""Qualification agent — OpenAI-scored ICP fit with defensive JSON parsing."""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

from config.constants import (
    QUALIFICATION_WEIGHTS,
    SCORING_FAILED_REASONING,
    FlagColor,
    YELLOW_THRESHOLD,
    score_to_flag,
    weighted_fit_score,
)
from repositories import LeadRepository
from utils.logger import get_logger

logger = get_logger("leadforge.qualification")

LLMInvoker = Callable[[str, str], Awaitable[str]]

_FALLBACK_RESULT: dict[str, Any] = {
    "industry_score": YELLOW_THRESHOLD,
    "size_score": YELLOW_THRESHOLD,
    "signal_score": YELLOW_THRESHOLD,
    "decision_maker_score": YELLOW_THRESHOLD,
    "fit_score": YELLOW_THRESHOLD,
    "flag": FlagColor.YELLOW.value,
    "reasoning": SCORING_FAILED_REASONING,
}

_SYSTEM_PROMPT = f"""You are a B2B lead qualification engine.
Score the lead against the ICP using this weighted rubric (each component 0-100):
- industry match: {QUALIFICATION_WEIGHTS['industry'] * 100:.0f}%
- company size match: {QUALIFICATION_WEIGHTS['size'] * 100:.0f}%
- buying/tech signal strength: {QUALIFICATION_WEIGHTS['signal'] * 100:.0f}%
- decision-maker clarity: {QUALIFICATION_WEIGHTS['decision_maker'] * 100:.0f}%

Respond with ONLY a single JSON object (no markdown, no commentary) using keys:
{{
  "industry_score": <0-100 integer>,
  "size_score": <0-100 integer>,
  "signal_score": <0-100 integer>,
  "decision_maker_score": <0-100 integer>,
  "reasoning": "<short explanation>"
}}
"""


def strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _clamp_score(value: Any, default: int = YELLOW_THRESHOLD) -> int:
    try:
        score = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(0, min(100, score))


def parse_score_response(raw: str) -> dict[str, Any]:
    """Parse LLM JSON defensively; never raise — return yellow fallback on failure."""
    try:
        cleaned = strip_markdown_fences(raw)
        # Prefer outermost object if model wraps extra text.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)

        industry = _clamp_score(data.get("industry_score"))
        size = _clamp_score(data.get("size_score"))
        signal = _clamp_score(data.get("signal_score"))
        decision_maker = _clamp_score(data.get("decision_maker_score"))
        fit = weighted_fit_score(industry, size, signal, decision_maker)
        flag = score_to_flag(fit)
        reasoning = str(data.get("reasoning") or "").strip() or SCORING_FAILED_REASONING

        return {
            "industry_score": industry,
            "size_score": size,
            "signal_score": signal,
            "decision_maker_score": decision_maker,
            "fit_score": fit,
            "flag": flag.value,
            "reasoning": reasoning,
        }
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("qualification parse fallback: %s", exc)
        return dict(_FALLBACK_RESULT)


async def default_claude_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output.

    Name kept as ``default_claude_invoke`` for patch compatibility in tests.
    """
    from pydantic import BaseModel, Field

    from helpers.llm_helper import invoke_llm_structured

    class QualificationLLMResult(BaseModel):
        industry_score: int = Field(ge=0, le=100)
        size_score: int = Field(ge=0, le=100)
        signal_score: int = Field(ge=0, le=100)
        decision_maker_score: int = Field(ge=0, le=100)
        reasoning: str

    return await invoke_llm_structured(system, user, QualificationLLMResult)


def _build_user_prompt(icp: dict[str, Any], lead: dict[str, Any]) -> str:
    payload = {
        "icp": {
            "industry": icp.get("industry"),
            "company_size": icp.get("company_size"),
            "location": icp.get("location"),
            "keywords": icp.get("keywords") or [],
        },
        "lead": {
            "company_name": lead.get("company_name"),
            "website": lead.get("website"),
            "domain": lead.get("domain"),
            "tech_stack": lead.get("tech_stack") or [],
            "recent_news": lead.get("recent_news"),
            "decision_maker": lead.get("decision_maker"),
            "funding": lead.get("funding"),
            "snippet": lead.get("snippet"),
        },
    }
    return (
        "Score this lead against the ICP. Return JSON only.\n"
        + json.dumps(payload, default=str)
    )


def _lead_row_payload(lead: dict[str, Any], scored: dict[str, Any]) -> dict[str, Any]:
    """Map enriched+scored candidate to LeadRepository fields (no string ids)."""
    flag_raw = scored.get("flag") or FlagColor.YELLOW.value
    try:
        flag = FlagColor(str(flag_raw).lower())
    except ValueError:
        flag = FlagColor.YELLOW

    return {
        "company_name": str(lead.get("company_name") or lead.get("domain") or "Unknown"),
        "website": str(lead.get("website") or ""),
        "tech_stack": lead.get("tech_stack") or [],
        "recent_news": lead.get("recent_news"),
        "decision_maker": lead.get("decision_maker"),
        "contact_email": lead.get("contact_email"),
        "fit_score": int(scored.get("fit_score") or YELLOW_THRESHOLD),
        "flag": flag,
        "reasoning": str(scored.get("reasoning") or SCORING_FAILED_REASONING),
    }


async def qualify_leads(
    enriched: list[dict[str, Any]],
    *,
    icp: dict[str, Any],
    pipeline_run_id: int,
    lead_repo: LeadRepository,
    llm_invoke: LLMInvoker | None = None,
) -> list[dict[str, Any]]:
    """
    Score enriched leads with OpenAI JSON output, persist Lead rows, return
    qualified candidate dicts for downstream graph nodes.
    """
    invoker = llm_invoke or default_claude_invoke
    if not enriched:
        return []

    qualified: list[dict[str, Any]] = []
    persist_rows: list[dict[str, Any]] = []

    for lead in enriched:
        try:
            raw = await invoker(_SYSTEM_PROMPT, _build_user_prompt(icp, lead))
            scored = parse_score_response(raw)
        except Exception as exc:  # noqa: BLE001 — never crash the pipeline
            logger.info("qualification LLM failure fallback: %s", exc)
            scored = dict(_FALLBACK_RESULT)

        merged = {
            **lead,
            "fit_score": scored["fit_score"],
            "flag": scored["flag"],
            "reasoning": scored["reasoning"],
            "industry_score": scored.get("industry_score"),
            "size_score": scored.get("size_score"),
            "signal_score": scored.get("signal_score"),
            "decision_maker_score": scored.get("decision_maker_score"),
        }
        qualified.append(merged)
        persist_rows.append(_lead_row_payload(lead, scored))

    await lead_repo.bulk_create_or_update(pipeline_run_id, persist_rows)
    return qualified
