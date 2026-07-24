import json
from typing import Any

import pytest

from config.constants import (
    GREEN_THRESHOLD,
    SCORING_FAILED_REASONING,
    YELLOW_THRESHOLD,
)
from models import PipelineRun, Tenant, User
from repositories import LeadRepository
from services.agents.qualification_agent import parse_score_response, qualify_leads


def _strong_json() -> str:
    return json.dumps(
        {
            "industry_score": 95,
            "size_score": 90,
            "signal_score": 85,
            "decision_maker_score": 80,
            "reasoning": "Exact SaaS industry, mid-market size, fresh funding signal, named CEO.",
        }
    )


def _weak_json() -> str:
    return json.dumps(
        {
            "industry_score": 15,
            "size_score": 10,
            "signal_score": 5,
            "decision_maker_score": 0,
            "reasoning": "Wrong vertical, enterprise-only footprint, no buying signals or contacts.",
        }
    )


async def _seed_run() -> PipelineRun:
    tenant = await Tenant.create(name="Qual Co", api_key="qual-key")
    user = await User.create(
        tenant_id=tenant.id,
        email="qual@example.com",
        hashed_password="hash",
    )
    return await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={
            "industry": "SaaS",
            "company_size": "11-50",
            "location": "US",
            "keywords": ["ai", "b2b"],
        },
        status="pending",
    )


def _enriched(company: str, domain: str) -> dict[str, Any]:
    return {
        "id": domain,
        "company_name": company,
        "website": f"https://{domain}",
        "domain": domain,
        "tech_stack": ["react", "stripe"],
        "recent_news": "Raised Series A",
        "decision_maker": {"name": "Ada Lovelace", "title": "CEO"},
        "funding": "Series A",
    }


@pytest.mark.asyncio
async def test_strong_icp_match_scores_green_with_reasoning(db, lead_repo):
    run = await _seed_run()

    async def llm(_system: str, _user: str) -> str:
        return _strong_json()

    qualified = await qualify_leads(
        [_enriched("Acme SaaS", "acme.example")],
        icp=run.icp_input,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
    )

    assert len(qualified) == 1
    assert qualified[0]["fit_score"] >= GREEN_THRESHOLD
    assert qualified[0]["flag"] == "green"
    assert "SaaS" in qualified[0]["reasoning"] or "industry" in qualified[0]["reasoning"].lower()


@pytest.mark.asyncio
async def test_weak_match_scores_below_yellow_threshold(db, lead_repo):
    run = await _seed_run()

    async def llm(_system: str, _user: str) -> str:
        return _weak_json()

    qualified = await qualify_leads(
        [_enriched("Random Shop", "random-shop.example")],
        icp=run.icp_input,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
    )

    assert qualified[0]["fit_score"] < YELLOW_THRESHOLD
    assert qualified[0]["flag"] == "red"


@pytest.mark.asyncio
async def test_malformed_llm_response_triggers_yellow_fallback_not_crash(db, lead_repo):
    run = await _seed_run()

    async def llm(_system: str, _user: str) -> str:
        return "```json\nnot valid json {{{\n```"

    qualified = await qualify_leads(
        [_enriched("Broken Score Co", "broken-score.example")],
        icp=run.icp_input,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
    )

    assert len(qualified) == 1
    assert qualified[0]["flag"] == "yellow"
    assert qualified[0]["fit_score"] == YELLOW_THRESHOLD
    assert qualified[0]["reasoning"] == SCORING_FAILED_REASONING


@pytest.mark.asyncio
async def test_parse_score_response_strips_fences_and_falls_back():
    scored = parse_score_response(
        "```json\n"
        + _strong_json()
        + "\n```"
    )
    assert scored["fit_score"] >= GREEN_THRESHOLD
    assert scored["flag"] == "green"

    fallback = parse_score_response("totally broken")
    assert fallback["flag"] == "yellow"
    assert fallback["reasoning"] == SCORING_FAILED_REASONING


@pytest.mark.asyncio
async def test_lead_rows_created_with_pipeline_and_tenant(db, lead_repo):
    run = await _seed_run()

    async def llm(_system: str, _user: str) -> str:
        return _strong_json()

    await qualify_leads(
        [
            _enriched("Acme SaaS", "acme.example"),
            _enriched("Beta Cloud", "beta.example"),
        ],
        icp=run.icp_input,
        pipeline_run_id=run.id,
        lead_repo=lead_repo,
        llm_invoke=llm,
    )

    # Verify via LeadRepository directly (not the API).
    rows = await LeadRepository().list_by_pipeline(run.id)
    assert len(rows) == 2
    for lead in rows:
        assert lead.pipeline_run_id == run.id
        await lead.fetch_related("pipeline_run")
        assert lead.pipeline_run.tenant_id == run.tenant_id
        assert lead.fit_score is not None
        assert lead.flag is not None
        assert lead.reasoning
