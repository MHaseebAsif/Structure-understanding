"""Personalization agent — OpenAI opener lines for green/yellow leads."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from config.constants import (
    OPENER_BANNED_PHRASES,
    OPENER_MAX_WORDS,
    FlagColor,
)
from models.lead import Lead
from repositories import LeadRepository
from utils.logger import get_logger

logger = get_logger("leadforge.personalization")

LLMInvoker = Callable[[str, str], Awaitable[str]]

_SYSTEM_PROMPT = f"""You write cold-email opener lines for B2B outreach.
Rules:
- Return ONLY the opener text (no quotes, no JSON, no preamble).
- Strictly fewer than 20 words (max {OPENER_MAX_WORDS}).
- Reference a concrete detail from the lead (news, funding, tech, or contact).
- Never use these banned filler phrases: {", ".join(OPENER_BANNED_PHRASES)}.
"""


@dataclass
class PersonalizationStats:
    llm_calls: int = 0
    template_fallbacks: int = 0
    processed: int = 0
    skipped_flags: list[str] = field(default_factory=list)


def word_count(text: str) -> int:
    return len([w for w in text.strip().split() if w])


def contains_banned_phrase(text: str) -> str | None:
    lower = text.lower()
    for phrase in OPENER_BANNED_PHRASES:
        if phrase in lower:
            return phrase
    return None


def validate_opener(text: str) -> tuple[bool, str]:
    """Return (ok, cleaned_or_reason)."""
    cleaned = text.strip().strip('"').strip("'")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return False, "empty"
    if word_count(cleaned) > OPENER_MAX_WORDS:
        return False, "too_long"
    banned = contains_banned_phrase(cleaned)
    if banned:
        return False, f"banned:{banned}"
    return True, cleaned


def _most_specific_field(lead: dict[str, Any] | Lead) -> tuple[str, str]:
    """Pick the richest enrichment signal for a template opener."""
    if isinstance(lead, Lead):
        data = {
            "company_name": lead.company_name,
            "recent_news": lead.recent_news,
            "decision_maker": lead.decision_maker,
            "tech_stack": lead.tech_stack,
            "funding": None,
        }
    else:
        data = lead

    company = str(data.get("company_name") or "your team")
    news = (data.get("recent_news") or "").strip()
    if news:
        snippet = " ".join(news.split()[:8])
        return "recent_news", snippet

    funding = (data.get("funding") or "").strip() if isinstance(data.get("funding"), str) else ""
    if funding:
        return "funding", funding

    dm = data.get("decision_maker") or {}
    if isinstance(dm, dict):
        name = (dm.get("name") or "").strip()
        title = (dm.get("title") or "").strip()
        if name and title:
            return "decision_maker", f"{name} ({title})"
        if name:
            return "decision_maker", name

    stack = data.get("tech_stack") or []
    if isinstance(stack, list) and stack:
        return "tech_stack", str(stack[0])

    return "company_name", company


def template_opener(lead: dict[str, Any] | Lead) -> str:
    kind, detail = _most_specific_field(lead)
    company = (
        lead.company_name
        if isinstance(lead, Lead)
        else str(lead.get("company_name") or "your team")
    )
    templates = {
        "recent_news": f"Saw {company} — {detail}. Still a priority this quarter?",
        "funding": f"Congrats on {company}'s {detail} — what's next on product?",
        "decision_maker": f"{detail} at {company} — curious about your current stack goals.",
        "tech_stack": f"Noticed {company} running {detail} — expanding that footprint?",
        "company_name": f"Following {company}'s trajectory — open to a quick comparison?",
    }
    opener = templates.get(kind, templates["company_name"])
    ok, cleaned = validate_opener(opener)
    if ok:
        return cleaned
    # Absolute last resort: truncate to word budget.
    words = opener.split()[:OPENER_MAX_WORDS]
    return " ".join(words)


async def default_claude_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) for a short opener line.

    Name kept as ``default_claude_invoke`` for patch compatibility in tests.
    """
    from helpers.llm_helper import invoke_llm_text

    return await invoke_llm_text(system, user, temperature=0.4, max_tokens=128)


def _lead_to_prompt_payload(lead: Lead) -> dict[str, Any]:
    return {
        "company_name": lead.company_name,
        "website": lead.website,
        "tech_stack": lead.tech_stack,
        "recent_news": lead.recent_news,
        "decision_maker": lead.decision_maker,
    }


def _build_user_prompt(lead: Lead) -> str:
    return (
        "Write one opener line for this lead:\n"
        + json.dumps(_lead_to_prompt_payload(lead), default=str)
    )


async def _generate_opener(
    lead: Lead,
    *,
    llm_invoke: LLMInvoker,
    stats: PersonalizationStats,
) -> str:
    last_failure = ""
    for attempt in range(2):
        user = _build_user_prompt(lead)
        if attempt == 1 and last_failure:
            user += (
                f"\nPrevious attempt failed validation ({last_failure}). "
                "Rewrite without banned phrases and under 20 words."
            )
        try:
            raw = await llm_invoke(_SYSTEM_PROMPT, user)
            stats.llm_calls += 1
        except Exception as exc:  # noqa: BLE001
            logger.info("personalization LLM error: %s", exc)
            stats.llm_calls += 1
            last_failure = "llm_error"
            continue

        ok, result = validate_opener(raw)
        if ok:
            return result
        last_failure = result
        logger.info(
            "opener validation failed for lead %s (attempt %s): %s",
            lead.id,
            attempt + 1,
            last_failure,
        )

    stats.template_fallbacks += 1
    return template_opener(lead)


async def personalize_leads(
    *,
    tenant_id: int,
    pipeline_run_id: int,
    lead_repo: LeadRepository,
    qualified: list[dict[str, Any]] | None = None,
    llm_invoke: LLMInvoker | None = None,
    stats: PersonalizationStats | None = None,
) -> list[dict[str, Any]]:
    """
    Personalize green/yellow Lead rows for this pipeline (via filter_by_flag).
    Red (and other) flags are never sent to the LLM.
    """
    invoker = llm_invoke or default_claude_invoke
    stats = stats or PersonalizationStats()

    green = await lead_repo.filter_by_flag(tenant_id, FlagColor.GREEN)
    yellow = await lead_repo.filter_by_flag(tenant_id, FlagColor.YELLOW)
    eligible = [
        lead
        for lead in (*green, *yellow)
        if lead.pipeline_run_id == pipeline_run_id
    ]

    qualified_by_website = {
        str(q.get("website") or ""): q for q in (qualified or []) if q.get("website")
    }
    qualified_by_name = {
        str(q.get("company_name") or ""): q
        for q in (qualified or [])
        if q.get("company_name")
    }

    personalized: list[dict[str, Any]] = []
    for lead in eligible:
        opener = await _generate_opener(lead, llm_invoke=invoker, stats=stats)
        updated = await lead_repo.update(lead.id, opener_line=opener)
        if updated is None:
            continue
        stats.processed += 1

        base = (
            qualified_by_website.get(lead.website)
            or qualified_by_name.get(lead.company_name)
            or {}
        )
        merged = {
            **base,
            "id": base.get("id", lead.id),
            "company_name": lead.company_name,
            "website": lead.website,
            "tech_stack": lead.tech_stack,
            "recent_news": lead.recent_news,
            "decision_maker": lead.decision_maker,
            "fit_score": lead.fit_score,
            "flag": lead.flag.value if hasattr(lead.flag, "value") else lead.flag,
            "reasoning": lead.reasoning,
            "opener_line": opener,
        }
        personalized.append(merged)

    return personalized
