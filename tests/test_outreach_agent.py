import json
from typing import Any

import pytest

from config.constants import AGENT_NAMES, FlagColor, PipelineRunStatus
from models import PipelineRun, Tenant, User
from repositories import (
    AgentStepLogRepository,
    LeadRepository,
    PipelineRunRepository,
)
from services.agents.graph import invoke_pipeline_graph
from services.agents.outreach_agent import (
    generate_outreach_sequences,
    parse_sequence_response,
)
from services.search_service import SearchResult, SearchService


async def _seed_run() -> tuple[Tenant, PipelineRun]:
    tenant = await Tenant.create(name="Outreach Co", api_key="outreach-key")
    user = await User.create(
        tenant_id=tenant.id,
        email="outreach@example.com",
        hashed_password="hash",
    )
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"industry": "SaaS", "keywords": ["ai"]},
        status=PipelineRunStatus.OUTREACH,
    )
    return tenant, run


def _sequence_json(company: str, hook: str) -> str:
    return json.dumps(
        {
            "touch_1": {
                "day": 1,
                "channel": "email",
                "subject": f"{company}: {hook}",
                "body": (
                    f"Saw {company}'s {hook}. Curious how you're staffing delivery "
                    "while the product surface keeps expanding."
                ),
            },
            "touch_2": {
                "day": 3,
                "channel": "email",
                "subject": f"Re: {company}: {hook}",
                "body": (
                    f"Following up on my note about {hook} — not restating the same pitch, "
                    f"just wondering which constraint is loudest for {company} right now."
                ),
            },
            "touch_3": {
                "day": 7,
                "channel": "email",
                "subject": f"Last ping — {company}",
                "body": (
                    f"I'll close the loop on {hook}. If useful later, happy to reconnect."
                ),
            },
        }
    )


@pytest.mark.asyncio
async def test_three_touches_generated_with_touch2_continuity(db, lead_repo, pipeline_run_repo):
    tenant, run = await _seed_run()
    await lead_repo.bulk_create_or_update(
        run.id,
        [
            {
                "company_name": "Nova Labs",
                "website": "https://nova.example",
                "tech_stack": ["kubernetes"],
                "recent_news": "Raised Series A for edge AI",
                "fit_score": 82,
                "flag": FlagColor.GREEN,
                "reasoning": "Strong SaaS + signal match",
                "opener_line": "Saw Nova Labs raise Series A for edge AI chips.",
            }
        ],
    )
    personalized = [
        {
            "id": "nova.example",
            "company_name": "Nova Labs",
            "website": "https://nova.example",
            "recent_news": "Raised Series A for edge AI",
            "opener_line": "Saw Nova Labs raise Series A for edge AI chips.",
            "fit_score": 82,
            "flag": "green",
        }
    ]

    async def llm(_system: str, _user: str) -> str:
        return _sequence_json("Nova Labs", "Series A for edge AI")

    results = await generate_outreach_sequences(
        personalized,
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        pipeline_repo=pipeline_run_repo,
        llm_invoke=llm,
    )

    assert len(results) == 1
    sequence = results[0]["sequence"]
    assert set(sequence) == {"touch_1", "touch_2", "touch_3"}
    t1 = sequence["touch_1"]["body"]
    t2 = sequence["touch_2"]["body"]
    t3 = sequence["touch_3"]["body"]
    assert "Series A" in t1
    # Continuity: touch_2 references touch_1's hook, not a blank restart.
    assert "Series A" in t2 or "edge AI" in t2
    assert "Following up" in t2 or "my note" in t2.lower()
    # Not a repeat pitch.
    assert t2.strip().lower() != t1.strip().lower()
    assert t3

    stored = await LeadRepository().list_by_pipeline(run.id)
    assert stored[0].sequence is not None
    assert stored[0].sequence["touch_2"]["body"] == t2


@pytest.mark.asyncio
async def test_pipeline_completed_only_after_every_qualifying_lead(db, lead_repo, pipeline_run_repo):
    tenant, run = await _seed_run()
    leads = [
        ("Alpha Co", "https://alpha.example", "hiring AI engineers"),
        ("Beta Co", "https://beta.example", "launched EU residency"),
    ]
    await lead_repo.bulk_create_or_update(
        run.id,
        [
            {
                "company_name": name,
                "website": website,
                "tech_stack": ["react"],
                "recent_news": news,
                "fit_score": 75,
                "flag": FlagColor.GREEN,
                "reasoning": "fit",
                "opener_line": f"Noticed {name}'s {news}.",
            }
            for name, website, news in leads
        ],
    )
    personalized = [
        {
            "id": website.split("//", 1)[-1],
            "company_name": name,
            "website": website,
            "recent_news": news,
            "opener_line": f"Noticed {name}'s {news}.",
            "fit_score": 75,
            "flag": "green",
        }
        for name, website, news in leads
    ]

    statuses: list[str] = []

    async def on_lead_processed(index: int, total: int) -> None:
        current = await pipeline_run_repo.find_by_id_and_tenant(tenant.id, run.id)
        assert current is not None
        statuses.append(current.status)
        # Must remain in outreach until the final lead is processed + mark_completed.
        if index < total:
            assert current.status != PipelineRunStatus.COMPLETED

    call_n = {"n": 0}

    async def llm(_system: str, user: str) -> str:
        call_n["n"] += 1
        company = "Alpha Co" if "Alpha" in user else "Beta Co"
        hook = "hiring AI engineers" if company.startswith("Alpha") else "launched EU residency"
        return _sequence_json(company, hook)

    await generate_outreach_sequences(
        personalized,
        tenant_id=tenant.id,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        pipeline_repo=pipeline_run_repo,
        llm_invoke=llm,
        on_lead_processed=on_lead_processed,
    )

    assert call_n["n"] == 2
    assert len(statuses) == 2
    assert all(s == PipelineRunStatus.OUTREACH for s in statuses)

    done = await pipeline_run_repo.find_by_id_and_tenant(tenant.id, run.id)
    assert done is not None
    assert done.status == PipelineRunStatus.COMPLETED
    assert done.completed_at is not None


@pytest.mark.asyncio
async def test_parse_sequence_strips_fences_and_falls_back():
    lead = {
        "company_name": "Acme",
        "opener_line": "Saw Acme ship SOC2.",
        "recent_news": "SOC2 Type II",
    }
    raw = "```json\n" + _sequence_json("Acme", "SOC2 Type II") + "\n```"
    parsed = parse_sequence_response(raw, lead)
    assert parsed["touch_1"]["subject"]
    assert "SOC2" in parsed["touch_2"]["body"]

    fallback = parse_sequence_response("not-json", lead)
    assert set(fallback) == {"touch_1", "touch_2", "touch_3"}


class _E2ESearchProvider:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        q = query.lower()
        if "ceo" in q or "founder" in q:
            return [
                SearchResult(
                    title="Ada Lovelace - CEO - Acme SaaS",
                    link="https://linkedin.com/in/ada",
                    snippet="CEO of Acme SaaS",
                )
            ]
        if "funding" in q or "raised" in q:
            return [
                SearchResult(
                    title="Acme SaaS raises Series A",
                    link="https://news.example/acme-a",
                    snippet="Raised $10M Series A for AI ops",
                )
            ]
        if "news" in q:
            return [
                SearchResult(
                    title="Acme SaaS expands into mid-market",
                    link="https://news.example/acme-expand",
                    snippet="Opened Austin GO-to-market hub",
                )
            ]
        return [
            SearchResult(title="Acme SaaS", link="https://acme-saas.example"),
            SearchResult(title="Beta Cloud", link="https://beta-cloud.example"),
            SearchResult(title="Gamma AI", link="https://gamma-ai.example"),
        ][:num]


def _company_from_payload(user: str) -> str:
    """Prefer the lead company_name field over incidental mention noise."""
    try:
        start = user.find("{")
        end = user.rfind("}")
        if start != -1 and end > start:
            payload = json.loads(user[start : end + 1])
            name = str(payload.get("company_name") or "")
            if name:
                return name
    except json.JSONDecodeError:
        pass
    # Prefer longer names first so "Acme SaaS" wins over bare "Acme".
    for name in ("Acme SaaS", "Beta Cloud", "Gamma AI"):
        if name.lower() in user.lower():
            return name
    return "your team"


def _e2e_llm() -> Any:
    async def _invoke(system: str, user: str) -> str:
        system_l = system.lower()
        company = _company_from_payload(user)
        if "touch_1" in system_l or "sequences" in system_l:
            hooks = {
                "Acme SaaS": "Series A for AI ops",
                "Acme": "Series A for AI ops",
                "Beta Cloud": "mid-market expansion",
                "Beta": "mid-market expansion",
                "Gamma AI": "Austin GTM hub",
                "Gamma": "Austin GTM hub",
            }
            hook = hooks.get(company, "recent product push")
            return _sequence_json(company, hook)
        if "opener" in system_l:
            openers = {
                "Acme SaaS": "Saw Acme SaaS Series A for AI ops — how is GTM reshaping?",
                "Acme": "Saw Acme's Series A for AI ops — how is GTM reshaping?",
                "Beta Cloud": "Noticed Beta Cloud's mid-market push — still hiring SE?",
                "Beta": "Noticed Beta Cloud's mid-market push — still hiring SE?",
                "Gamma AI": "Saw Gamma AI expand Austin — what's next on product?",
                "Gamma": "Saw Gamma AI expand Austin — what's next on product?",
            }
            return openers.get(
                company, f"Noticed {company}'s latest move — open to a quick compare?"
            )
        # Strong scores for every lead so outreach runs on all.
        return json.dumps(
            {
                "industry_score": 88,
                "size_score": 80,
                "signal_score": 85,
                "decision_maker_score": 78,
                "reasoning": "Clear SaaS ICP match with buying signals",
            }
        )

    return _invoke


@pytest.mark.asyncio
async def test_full_pipeline_steps_11_to_15_end_to_end(db):
    """Full graph discovery→outreach on a realistic ICP (stubbed externals)."""
    tenant = await Tenant.create(name="E2E Co", api_key="e2e-outreach")
    user = await User.create(
        tenant_id=tenant.id,
        email="e2e-outreach@example.com",
        hashed_password="hash",
    )
    icp = {
        "industry": "B2B SaaS",
        "company_size": "11-50",
        "location": "United States",
        "keywords": ["ai", "ops", "automation"],
        "target_count": 3,
    }
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input=icp,
        status=PipelineRunStatus.PENDING,
    )
    step_repo = AgentStepLogRepository()
    await step_repo.bulk_create_for_pipeline(
        run.id,
        [{"agent_name": a.value, "status": "pending"} for a in AGENT_NAMES],
    )

    result = await invoke_pipeline_graph(
        pipeline_run_id=run.id,
        tenant_id=tenant.id,
        icp=icp,
        step_log_repo=step_repo,
        pipeline_repo=PipelineRunRepository(),
        search_service=SearchService(_E2ESearchProvider()),
        llm_invoke=_e2e_llm(),
    )

    await run.refresh_from_db()
    assert run.status == PipelineRunStatus.COMPLETED
    assert run.completed_at is not None

    final = result["final_leads"]
    assert len(final) >= 1
    personalized = [lead for lead in final if lead.get("sequence")]
    assert personalized, "expected qualifying leads with outreach sequences"

    # Manual review checkpoint (pytest -s).
    for lead in personalized:
        seq = lead["sequence"]
        print(f"\n[e2e review] {lead.get('company_name')}")
        print(f"  opener: {lead.get('opener_line')}")
        print(f"  touch_1: {seq['touch_1']['subject']} | {seq['touch_1']['body'][:120]}")
        print(f"  touch_2: {seq['touch_2']['subject']} | {seq['touch_2']['body'][:120]}")
        print(f"  touch_3: {seq['touch_3']['subject']} | {seq['touch_3']['body'][:120]}")
        assert set(seq) == {"touch_1", "touch_2", "touch_3"}
        assert seq["touch_2"]["body"].strip().lower() != seq["touch_1"]["body"].strip().lower()
        company = str(lead.get("company_name") or "")
        assert company.split()[0] in seq["touch_1"]["body"] or company in seq["touch_1"]["subject"]
        assert (
            "my note" in seq["touch_2"]["body"].lower()
            or "Following up" in seq["touch_2"]["body"]
        )

    stored = await LeadRepository().list_by_pipeline(run.id)
    assert all(lead.sequence is not None for lead in stored if lead.flag != FlagColor.RED)
