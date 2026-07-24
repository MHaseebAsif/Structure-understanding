"""Outreach agent — OpenAI 3-touch sequences and pipeline completion."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from config.constants import PipelineRunStatus
from repositories import LeadRepository, PipelineRunRepository
from utils.logger import get_logger

logger = get_logger("leadforge.outreach")

LLMInvoker = Callable[[str, str], Awaitable[str]]

_SYSTEM_PROMPT = """You write B2B cold-email sequences.
Return ONLY a single JSON object (no markdown) with this exact shape:
{
  "touch_1": {"day": 1, "channel": "email", "subject": "...", "body": "..."},
  "touch_2": {"day": 3, "channel": "email", "subject": "...", "body": "..."},
  "touch_3": {"day": 7, "channel": "email", "subject": "...", "body": "..."}
}
Rules:
- touch_1 opens with the provided opener_line and one concrete company detail.
- touch_2 must continuity-reference touch_1 (quote or paraphrase a specific point)
  and must NOT repeat the same pitch word-for-word.
- touch_3 is a short break-up / last-nudge email.
- Keep each body under 90 words. No generic filler.
"""


def strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _as_touch(value: Any, *, day: int, fallback_subject: str, fallback_body: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {
            "day": day,
            "channel": "email",
            "subject": fallback_subject,
            "body": fallback_body,
        }
    return {
        "day": int(value.get("day") or day),
        "channel": str(value.get("channel") or "email"),
        "subject": str(value.get("subject") or fallback_subject).strip(),
        "body": str(value.get("body") or fallback_body).strip(),
    }


def template_sequence(lead: dict[str, Any]) -> dict[str, Any]:
    company = str(lead.get("company_name") or "your team")
    opener = str(lead.get("opener_line") or f"Following {company}'s recent momentum.")
    news = str(lead.get("recent_news") or "your recent updates").strip()
    hook = " ".join(news.split()[:6]) if news else "your latest move"
    return {
        "touch_1": {
            "day": 1,
            "channel": "email",
            "subject": f"Quick thought for {company}",
            "body": f"{opener} Curious how {company} is prioritizing {hook} this quarter.",
        },
        "touch_2": {
            "day": 3,
            "channel": "email",
            "subject": f"Re: Quick thought for {company}",
            "body": (
                f"Following up on my note about {hook} at {company} — "
                "happy to share how similar teams handled the same constraint."
            ),
        },
        "touch_3": {
            "day": 7,
            "channel": "email",
            "subject": f"Closing the loop — {company}",
            "body": (
                f"I'll leave this here in case {hook} is still on your radar. "
                "If timing is wrong, no worries — either way, appreciate your time."
            ),
        },
    }


def parse_sequence_response(raw: str, lead: dict[str, Any]) -> dict[str, Any]:
    """Parse forced JSON sequence; fall back to template on failure."""
    try:
        cleaned = strip_markdown_fences(raw)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("no object", cleaned, 0)
        data = json.loads(cleaned[start : end + 1])
        if not isinstance(data, dict):
            raise json.JSONDecodeError("not an object", cleaned, 0)

        company = str(lead.get("company_name") or "your team")
        fallback = template_sequence(lead)
        sequence = {
            "touch_1": _as_touch(
                data.get("touch_1"),
                day=1,
                fallback_subject=fallback["touch_1"]["subject"],
                fallback_body=fallback["touch_1"]["body"],
            ),
            "touch_2": _as_touch(
                data.get("touch_2"),
                day=3,
                fallback_subject=fallback["touch_2"]["subject"],
                fallback_body=fallback["touch_2"]["body"],
            ),
            "touch_3": _as_touch(
                data.get("touch_3"),
                day=7,
                fallback_subject=fallback["touch_3"]["subject"],
                fallback_body=fallback["touch_3"]["body"],
            ),
        }
        # Continuity guard: if touch_2 looks like a total restart, blend a hook.
        t1 = sequence["touch_1"]["body"]
        t2 = sequence["touch_2"]["body"]
        if t1 and t2 and t1.strip().lower() == t2.strip().lower():
            sequence["touch_2"]["body"] = (
                f"Following up on my earlier note — {t1.split('.')[0].strip()}. "
                f"Open to a short compare for {company}?"
            )
        return sequence
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.info("outreach parse fallback: %s", exc)
        return template_sequence(lead)


async def default_claude_invoke(system: str, user: str) -> str:
    """Call OpenAI (gpt-4o-mini) with forced structured JSON output.

    Name kept as ``default_claude_invoke`` for patch compatibility in tests.
    """
    from pydantic import BaseModel, Field

    from helpers.llm_helper import invoke_llm_structured

    class Touch(BaseModel):
        day: int = Field(ge=1)
        channel: str = "email"
        subject: str
        body: str

    class SequenceLLMResult(BaseModel):
        touch_1: Touch
        touch_2: Touch
        touch_3: Touch

    return await invoke_llm_structured(
        system, user, SequenceLLMResult, temperature=0.3, max_tokens=2048
    )


def _build_user_prompt(lead: dict[str, Any]) -> str:
    payload = {
        "company_name": lead.get("company_name"),
        "website": lead.get("website"),
        "opener_line": lead.get("opener_line"),
        "recent_news": lead.get("recent_news"),
        "tech_stack": lead.get("tech_stack"),
        "decision_maker": lead.get("decision_maker"),
        "fit_score": lead.get("fit_score"),
        "reasoning": lead.get("reasoning"),
    }
    return (
        "Generate the 3-touch email sequence for this personalized lead. "
        "JSON only.\n"
        + json.dumps(payload, default=str)
    )


async def generate_outreach_sequences(
    personalized: list[dict[str, Any]],
    *,
    tenant_id: int,
    pipeline_run_id: int,
    lead_repo: LeadRepository,
    pipeline_repo: PipelineRunRepository,
    llm_invoke: LLMInvoker | None = None,
    mark_completed: bool = True,
    on_lead_processed: Callable[[int, int], Awaitable[None] | None] | None = None,
) -> list[dict[str, Any]]:
    """
    Generate/persist a 3-touch sequence for each personalized lead, then mark
    the pipeline run completed once every qualifying lead is finished.
    """
    invoker = llm_invoke or default_claude_invoke
    db_leads = await lead_repo.list_by_pipeline(pipeline_run_id)
    by_website = {lead.website: lead for lead in db_leads}

    results: list[dict[str, Any]] = []
    total = len(personalized)
    for index, lead in enumerate(personalized, start=1):
        try:
            raw = await invoker(_SYSTEM_PROMPT, _build_user_prompt(lead))
            sequence = parse_sequence_response(raw, lead)
        except Exception as exc:  # noqa: BLE001
            logger.info("outreach LLM failure fallback: %s", exc)
            sequence = template_sequence(lead)

        website = str(lead.get("website") or "")
        db_lead = by_website.get(website)
        if db_lead is not None:
            await lead_repo.update(db_lead.id, sequence=sequence)

        merged = {**lead, "sequence": sequence}
        results.append(merged)

        if on_lead_processed is not None:
            maybe = on_lead_processed(index, total)
            if maybe is not None and hasattr(maybe, "__await__"):
                await maybe  # type: ignore[misc]

    if mark_completed:
        # Completed only after every qualifying lead has a sequence.
        await pipeline_repo.update_status(
            tenant_id,
            pipeline_run_id,
            PipelineRunStatus.COMPLETED,
            completed_at=datetime.now(timezone.utc),
        )

    return results
