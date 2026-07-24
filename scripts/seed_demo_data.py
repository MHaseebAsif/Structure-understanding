"""
One-off dev seed — realistic pipelines/leads/agent-steps/voice history for a
given user, so the dashboard has real-looking demo data instead of an empty
or sparse workspace. Run inside the backend container:

    docker exec leadforge-backend python scripts/seed_demo_data.py <email>
"""

from __future__ import annotations

import asyncio
import random
import sys
from datetime import datetime, timedelta, timezone

from config.constants import (
    AGENT_NAMES,
    AgentStepStatus,
    CompassCommandStatus,
    FlagColor,
    OutreachStatus,
    PipelineRunStatus,
)
from config.database import close_db, init_db

random.seed(7)

PIPELINES = [
    {
        "industry": "SaaS",
        "location": "San Francisco, US",
        "company_size": "11-50",
        "keywords": ["b2b", "saas", "product-led"],
        "target_count": 8,
        "leads": [
            ("Northwind Analytics", "northwindanalytics.io", ["react", "stripe", "hubspot"], 88, "green"),
            ("Fieldstone CRM", "fieldstonecrm.com", ["vue", "intercom"], 74, "green"),
            ("Cobalt Metrics", "cobaltmetrics.dev", ["next.js", "segment"], 69, "yellow"),
            ("Lumenly", "lumenly.app", ["react", "stripe"], 91, "green"),
            ("Driftwood Ops", "driftwoodops.com", ["angular"], 52, "yellow"),
            ("Parallel Stack", "parallelstack.io", ["shopify"], 34, "red"),
            ("Ember Cloud", "embercloud.dev", ["react", "cloudflare"], 77, "green"),
            ("Haven Sync", "havensync.com", ["wordpress"], 41, "yellow"),
        ],
    },
    {
        "industry": "Fintech",
        "location": "London, UK",
        "company_size": "51-200",
        "keywords": ["payments", "banking-as-a-service"],
        "target_count": 6,
        "leads": [
            ("Meridian Pay", "meridianpay.co.uk", ["stripe", "salesforce"], 93, "green"),
            ("Ledgerline", "ledgerline.finance", ["react", "hubspot"], 81, "green"),
            ("Kestrel Capital Tools", "kestrelcapitaltools.com", ["angular"], 58, "yellow"),
            ("Thistle Banking", "thistlebanking.co.uk", ["vue"], 47, "yellow"),
            ("Oakmoor Finance", "oakmoorfinance.com", ["wordpress"], 29, "red"),
            ("Vantage Ledger", "vantageledger.io", ["next.js", "stripe"], 85, "green"),
        ],
    },
    {
        "industry": "Healthtech",
        "location": "Toronto, CA",
        "company_size": "11-50",
        "keywords": ["clinical software", "patient engagement"],
        "target_count": 5,
        "leads": [
            ("Clearwell Health", "clearwellhealth.ca", ["react", "intercom"], 79, "green"),
            ("Northshore Clinical", "northshoreclinical.com", ["wordpress"], 44, "yellow"),
            ("Pulseform", "pulseform.io", ["vue", "segment"], 66, "yellow"),
            ("Ridgeline Care", "ridgelinecare.ca", ["angular"], 38, "red"),
            ("Bellwood Diagnostics", "bellwooddiagnostics.com", ["shopify"], 71, "green"),
        ],
    },
    {
        "industry": "E-commerce",
        "location": "Berlin, DE",
        "company_size": "1-10",
        "keywords": ["dtc", "shopify plus"],
        "target_count": 7,
        "leads": [
            ("Glasfaser Goods", "glasfasergoods.de", ["shopify"], 82, "green"),
            ("Nordlicht Wear", "nordlichtwear.com", ["shopify", "hubspot"], 75, "green"),
            ("Steingut Home", "steinguthome.de", ["wordpress"], 51, "yellow"),
            ("Kiefer & Co", "kieferandco.com", ["shopify"], 63, "yellow"),
            ("Birkenfeld Studio", "birkenfeldstudio.de", ["wordpress"], 27, "red"),
            ("Moosgrun", "moosgrun.com", ["shopify", "stripe"], 89, "green"),
            ("Talweg Supply", "talwegsupply.de", ["angular"], 46, "yellow"),
        ],
    },
]

RUNNING_PIPELINE = {
    "industry": "Marketing agencies",
    "location": "Karachi, PK",
    "company_size": "11-50",
    "keywords": ["performance marketing", "growth"],
    "target_count": 10,
}

TOUCH_SUBJECTS = [
    "Quick thought on {company}",
    "Idea for {company}'s pipeline",
    "Noticed {company}'s recent momentum",
]

VOICE_HISTORY = [
    ("run_pipeline", "find me leads in the SaaS space around San Francisco"),
    ("check_quota_status", "how's my quota looking"),
    ("read_top_leads", "read me the top leads from that last run"),
    ("run_pipeline", "search for fintech companies in London"),
    ("list_recent_pipelines", "show my recent pipeline runs"),
    ("run_pipeline", "find healthtech leads in Toronto"),
    ("get_pipeline_cost", "how much did that run cost"),
    ("run_pipeline", "find dtc ecommerce brands in Berlin on shopify"),
    ("export_to_crm", "push the green leads to the crm"),
]


def _sequence(company: str) -> dict:
    subject = random.choice(TOUCH_SUBJECTS).format(company=company)
    return {
        "touch_1": {
            "day": 1,
            "channel": "email",
            "subject": subject,
            "body": f"Saw {company}'s recent traction — curious how you're thinking about pipeline this quarter.",
        },
        "touch_2": {
            "day": 3,
            "channel": "email",
            "subject": f"Re: {subject}",
            "body": f"Following up on my note about {company} — happy to share how similar teams approached this.",
        },
        "touch_3": {
            "day": 7,
            "channel": "email",
            "subject": f"Closing the loop — {company}",
            "body": f"I'll leave this here in case it's still relevant for {company}. No worries either way.",
        },
    }


def _outreach_status(flag: str) -> tuple[OutreachStatus, str | None]:
    if flag != "green":
        return OutreachStatus.DRAFTED, None
    roll = random.random()
    if roll < 0.6:
        return OutreachStatus.SENT, "sent"
    if roll < 0.8:
        return OutreachStatus.SKIPPED_NO_EMAIL, "skip"
    return OutreachStatus.DRAFTED, None


async def _seed_pipeline(tenant, user, spec: dict, *, days_ago: int) -> None:
    from models import AgentStepLog, Lead, PipelineRun

    created_at = datetime.now(timezone.utc) - timedelta(days=days_ago, hours=random.randint(0, 20))
    completed_at = created_at + timedelta(minutes=random.randint(2, 6))

    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={
            "industry": spec["industry"],
            "location": spec["location"],
            "company_size": spec["company_size"],
            "keywords": spec["keywords"],
            "target_count": spec["target_count"],
        },
        status=PipelineRunStatus.COMPLETED,
        created_at=created_at,
        completed_at=completed_at,
    )

    step_time = created_at
    for agent in AGENT_NAMES:
        step_start = step_time
        step_time = step_time + timedelta(seconds=random.randint(15, 90))
        await AgentStepLog.create(
            pipeline_run_id=run.id,
            agent_name=agent.value,
            status=AgentStepStatus.DONE,
            started_at=step_start,
            completed_at=step_time,
        )

    for company, domain, tech_stack, score, flag in spec["leads"]:
        flag_enum = FlagColor(flag)
        has_email = flag != "red" and random.random() < 0.85
        contact_email = f"hello@{domain}" if has_email else None
        sequence = _sequence(company) if flag != "red" else None
        outreach_status, _ = _outreach_status(flag) if sequence else (OutreachStatus.DRAFTED, None)
        if not contact_email:
            outreach_status = OutreachStatus.SKIPPED_NO_EMAIL if sequence else OutreachStatus.DRAFTED
        sent_at = completed_at + timedelta(minutes=random.randint(1, 30)) if outreach_status == OutreachStatus.SENT else None

        await Lead.create(
            pipeline_run_id=run.id,
            company_name=company,
            website=f"https://{domain}",
            tech_stack=tech_stack,
            recent_news=f"{company} recently expanded their team." if random.random() < 0.5 else None,
            decision_maker={
                "name": random.choice(["Alex Rivera", "Jordan Lee", "Sam Whitfield", "Priya Nair", "Chris Bauer"]),
                "title": random.choice(["CEO", "Founder", "VP Growth", "Head of Revenue"]),
                "source": f"https://{domain}/about",
                "snippet": f"Leadership at {company}",
            },
            contact_email=contact_email,
            fit_score=score,
            flag=flag_enum,
            reasoning=f"{'Strong' if flag == 'green' else 'Partial' if flag == 'yellow' else 'Weak'} fit against ICP — "
            f"industry alignment {'high' if flag == 'green' else 'moderate' if flag == 'yellow' else 'low'}.",
            opener_line=f"Saw {company}'s work in {spec['industry'].lower()} — impressive momentum this year."
            if flag != "red"
            else None,
            sequence=sequence,
            outreach_status=outreach_status,
            outreach_sent_at=sent_at,
        )

    print(f"seeded pipeline #{run.id} ({spec['industry']} / {spec['location']}) with {len(spec['leads'])} leads")


async def _seed_running_pipeline(tenant, user) -> None:
    from models import AgentStepLog, PipelineRun

    created_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    run = await PipelineRun.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={
            "industry": RUNNING_PIPELINE["industry"],
            "location": RUNNING_PIPELINE["location"],
            "company_size": RUNNING_PIPELINE["company_size"],
            "keywords": RUNNING_PIPELINE["keywords"],
            "target_count": RUNNING_PIPELINE["target_count"],
        },
        status=PipelineRunStatus.QUALIFICATION,
        created_at=created_at,
    )

    done_agents = list(AGENT_NAMES)[:3]
    running_agent = list(AGENT_NAMES)[3]
    pending_agents = list(AGENT_NAMES)[4:]

    step_time = created_at
    for agent in done_agents:
        step_start = step_time
        step_time = step_time + timedelta(seconds=random.randint(15, 60))
        await AgentStepLog.create(
            pipeline_run_id=run.id,
            agent_name=agent.value,
            status=AgentStepStatus.DONE,
            started_at=step_start,
            completed_at=step_time,
        )
    await AgentStepLog.create(
        pipeline_run_id=run.id,
        agent_name=running_agent.value,
        status=AgentStepStatus.RUNNING,
        started_at=step_time,
    )
    for agent in pending_agents:
        await AgentStepLog.create(
            pipeline_run_id=run.id,
            agent_name=agent.value,
            status=AgentStepStatus.PENDING,
        )

    print(f"seeded in-progress pipeline #{run.id} ({RUNNING_PIPELINE['industry']})")


async def _seed_voice_history(tenant, user, pipeline_ids: list[int]) -> None:
    from models import CompassCommandLog

    now = datetime.now(timezone.utc)
    for i, (capability, transcript) in enumerate(VOICE_HISTORY):
        created_at = now - timedelta(days=len(VOICE_HISTORY) - i, hours=random.randint(0, 12))
        pipeline_id = random.choice(pipeline_ids) if capability in {"run_pipeline", "read_top_leads", "get_pipeline_cost", "export_to_crm"} else None
        await CompassCommandLog.create(
            tenant_id=tenant.id,
            user_id=user.id,
            transcript=transcript,
            matched_capability=capability,
            status=CompassCommandStatus.COMPLETED,
            status_history=[
                {"status": "received", "at": created_at.isoformat()},
                {"status": "completed", "at": (created_at + timedelta(seconds=8)).isoformat()},
            ],
            pipeline_run_id=pipeline_id,
            created_at=created_at,
            completed_at=created_at + timedelta(seconds=8),
        )
    print(f"seeded {len(VOICE_HISTORY)} compass command log entries")


async def main(email: str) -> None:
    await init_db()
    from models import Tenant, User

    user = await User.get_or_none(email=email)
    if user is None:
        print(f"no user found with email={email}")
        return
    tenant = await Tenant.get(id=user.tenant_id)

    if not user.is_verified:
        user.is_verified = True
        await user.save()
        print(f"marked {email} as verified")

    pipeline_ids: list[int] = []
    for i, spec in enumerate(PIPELINES):
        from models import PipelineRun

        before = await PipelineRun.filter(tenant_id=tenant.id).count()
        await _seed_pipeline(tenant, user, spec, days_ago=(len(PIPELINES) - i) * 2)
        after = await PipelineRun.all().order_by("-id").first()
        pipeline_ids.append(after.id)

    await _seed_running_pipeline(tenant, user)
    await _seed_voice_history(tenant, user, pipeline_ids)

    await close_db()
    print("done")


if __name__ == "__main__":
    target_email = sys.argv[1] if len(sys.argv) > 1 else "haseebasif.edu@gmail.com"
    asyncio.run(main(target_email))
