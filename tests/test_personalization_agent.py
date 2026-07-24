from typing import Any

import pytest

from config.constants import (
    FlagColor,
    OPENER_BANNED_PHRASES,
    OPENER_MAX_WORDS,
)
from models import PipelineRun, Tenant, User
from repositories import LeadRepository
from services.agents.personalization_agent import (
    PersonalizationStats,
    contains_banned_phrase,
    personalize_leads,
    template_opener,
    validate_opener,
    word_count,
)


async def _seed_run() -> tuple[Tenant, PipelineRun]:
    tenant = await Tenant.create(name="Perso Co", api_key="perso-key")
    user = await User.create(
        tenant_id=tenant.id,
        email="perso@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS"},
        status="pending",
    )
    return tenant, run


async def _create_lead(
    lead_repo: LeadRepository,
    pipeline_run_id: int,
    *,
    company: str,
    website: str,
    flag: FlagColor,
    fit_score: int,
    recent_news: str | None = None,
    decision_maker: dict[str, Any] | None = None,
    tech_stack: list[str] | None = None,
) -> Any:
    rows = await lead_repo.bulk_create_or_update(
        pipeline_run_id,
        [
            {
                "company_name": company,
                "website": website,
                "tech_stack": tech_stack or ["react"],
                "recent_news": recent_news,
                "decision_maker": decision_maker,
                "fit_score": fit_score,
                "flag": flag,
                "reasoning": f"{flag.value} fit",
            }
        ],
    )
    return rows[0]


@pytest.mark.asyncio
async def test_red_flagged_leads_skipped_with_zero_llm_calls(db, lead_repo):
    tenant, run = await _seed_run()
    await _create_lead(
        lead_repo,
        run.id,
        company="Red Co",
        website="https://red.example",
        flag=FlagColor.RED,
        fit_score=10,
        recent_news="Won industry award",
    )
    await _create_lead(
        lead_repo,
        run.id,
        company="Green Co",
        website="https://green.example",
        flag=FlagColor.GREEN,
        fit_score=85,
        recent_news="Opened Austin office",
    )
    await _create_lead(
        lead_repo,
        run.id,
        company="Yellow Co",
        website="https://yellow.example",
        flag=FlagColor.YELLOW,
        fit_score=55,
        recent_news="Hiring growth marketers",
    )

    calls: list[str] = []

    async def llm(system: str, user: str) -> str:
        calls.append(user)
        if "Green" in user:
            return "Saw Green Co open Austin — how is expansion going?"
        return "Noticed Yellow Co hiring marketers — still ramping campaigns?"

    stats = PersonalizationStats()
    personalized = await personalize_leads(
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
        stats=stats,
    )

    assert stats.llm_calls == 2
    assert len(calls) == 2
    assert all("Red Co" not in c for c in calls)
    assert {p["company_name"] for p in personalized} == {"Green Co", "Yellow Co"}
    red = await lead_repo.filter_by_flag(tenant.id, FlagColor.RED)
    assert red[0].opener_line is None


@pytest.mark.asyncio
async def test_five_opener_lines_are_genuinely_specific(db, lead_repo):
    tenant, run = await _seed_run()
    fixtures = [
        (
            "Nova Labs",
            "https://nova.example",
            "Raised $12M Series A for edge AI chips",
            "edge AI chips",
        ),
        (
            "Harbor CRM",
            "https://harbor.example",
            "Launched EU data residency for GDPR buyers",
            "EU data residency",
        ),
        (
            "PulseBio",
            "https://pulse.example",
            "FDA clearance for at-home cardiac monitor",
            "FDA clearance",
        ),
        (
            "StackForge",
            "https://stackforge.example",
            "Migrated core platform onto Kubernetes",
            "Kubernetes",
        ),
        (
            "Lumen Pay",
            "https://lumen.example",
            "Partnered with Stripe for instant payouts",
            "Stripe",
        ),
    ]
    for company, website, news, _token in fixtures:
        await _create_lead(
            lead_repo,
            run.id,
            company=company,
            website=website,
            flag=FlagColor.GREEN,
            fit_score=80,
            recent_news=news,
        )

    async def llm(_system: str, user: str) -> str:
        for company, _website, news, token in fixtures:
            if company in user:
                # Specific openers for manual review (printed below).
                return f"Noticed {company}'s {token} news — what's next?"
        return "Generic should not appear for these fixtures today."

    stats = PersonalizationStats()
    personalized = await personalize_leads(
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
        stats=stats,
    )

    assert len(personalized) == 5
    openers = [p["opener_line"] for p in personalized]
    # Manual-review checkpoint: print for human inspection in pytest -s.
    for opener in openers:
        print(f"[opener review] {opener}")
        assert word_count(opener) <= OPENER_MAX_WORDS
        assert contains_banned_phrase(opener) is None

    assert len(set(openers)) == 5
    for _company, _website, _news, token in fixtures:
        assert any(token.lower() in o.lower() for o in openers)
    assert stats.llm_calls == 5
    assert stats.template_fallbacks == 0


@pytest.mark.asyncio
async def test_banned_phrase_response_triggers_retry(db, lead_repo):
    tenant, run = await _seed_run()
    await _create_lead(
        lead_repo,
        run.id,
        company="Retry Co",
        website="https://retry.example",
        flag=FlagColor.GREEN,
        fit_score=78,
        recent_news="Shipped SOC2 Type II",
    )

    calls: list[int] = []

    async def llm(_system: str, _user: str) -> str:
        calls.append(1)
        if len(calls) == 1:
            return f"{OPENER_BANNED_PHRASES[0].title()} — saw your SOC2 news."
        return "Saw Retry Co ship SOC2 Type II — still hardening security?"

    stats = PersonalizationStats()
    personalized = await personalize_leads(
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
        stats=stats,
    )

    assert len(calls) == 2
    assert stats.llm_calls == 2
    assert stats.template_fallbacks == 0
    assert contains_banned_phrase(personalized[0]["opener_line"]) is None
    assert "SOC2" in personalized[0]["opener_line"]


@pytest.mark.asyncio
async def test_template_fallback_when_both_llm_attempts_fail(db, lead_repo):
    tenant, run = await _seed_run()
    lead = await _create_lead(
        lead_repo,
        run.id,
        company="Fallback Co",
        website="https://fallback.example",
        flag=FlagColor.YELLOW,
        fit_score=50,
        recent_news="Opened a Berlin R&D hub for robotics",
    )

    async def llm(_system: str, _user: str) -> str:
        # Always banned + long enough to fail validation.
        return (
            "Hope this finds you well just reaching out to discuss synergies "
            "and circle back on your roadmap sometime soon please."
        )

    stats = PersonalizationStats()
    personalized = await personalize_leads(
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
        stats=stats,
    )

    assert stats.llm_calls == 2
    assert stats.template_fallbacks == 1
    opener = personalized[0]["opener_line"]
    assert "Berlin" in opener or "robotics" in opener or "Fallback" in opener
    ok, cleaned = validate_opener(opener)
    assert ok, cleaned

    refreshed = await lead_repo.get_by_id(lead.id)
    assert refreshed is not None
    assert refreshed.opener_line == opener


@pytest.mark.asyncio
async def test_template_opener_uses_most_specific_field():
    opener = template_opener(
        {
            "company_name": "Acme",
            "recent_news": "Launched carbon accounting for mid-market SaaS",
            "tech_stack": ["react"],
            "decision_maker": {"name": "Ada", "title": "CEO"},
        }
    )
    assert "carbon" in opener.lower() or "accounting" in opener.lower()
    assert word_count(opener) <= OPENER_MAX_WORDS
