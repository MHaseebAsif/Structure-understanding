from datetime import datetime, timedelta, timezone

import pytest

from config.constants import AgentName, AgentStepStatus, FlagColor, PipelineRunStatus


async def _seed_tenant_user_run(tenant_repo, user_repo, pipeline_run_repo, *, api_key: str):
    tenant = await tenant_repo.create(name=f"Tenant {api_key}", api_key=api_key)
    user = await user_repo.create(
        tenant_id=tenant.id,
        email=f"{api_key}@example.com",
        hashed_password="hash",
    )
    run = await pipeline_run_repo.create(
        tenant_id=tenant.id,
        user_id=user.id,
        icp_input={"icp": api_key},
        status=PipelineRunStatus.PENDING,
    )
    return tenant, user, run


@pytest.mark.asyncio
async def test_tenant_repository_crud_and_find_by_api_key(db, tenant_repo):
    created = await tenant_repo.create(name="Acme", api_key="key-acme")
    assert created.id is not None

    fetched = await tenant_repo.get_by_id(created.id)
    assert fetched is not None
    assert fetched.name == "Acme"

    by_key = await tenant_repo.find_by_api_key("key-acme")
    assert by_key is not None
    assert by_key.id == created.id
    assert await tenant_repo.find_by_api_key("missing") is None

    updated = await tenant_repo.update(created.id, name="Acme Updated")
    assert updated is not None
    assert updated.name == "Acme Updated"

    listed = await tenant_repo.list()
    assert len(listed) == 1

    assert await tenant_repo.delete(created.id) is True
    assert await tenant_repo.get_by_id(created.id) is None


@pytest.mark.asyncio
async def test_user_repository_find_by_email_scoped_by_tenant(
    db, tenant_repo, user_repo
):
    t1 = await tenant_repo.create(name="T1", api_key="u-t1")
    t2 = await tenant_repo.create(name="T2", api_key="u-t2")
    await user_repo.create(
        tenant_id=t1.id, email="shared@example.com", hashed_password="h1"
    )
    await user_repo.create(
        tenant_id=t2.id, email="shared@example.com", hashed_password="h2"
    )

    found = await user_repo.find_by_email(t1.id, "shared@example.com")
    assert found is not None
    assert found.tenant_id == t1.id
    assert found.hashed_password == "h1"

    assert await user_repo.find_by_email(t2.id, "missing@example.com") is None


@pytest.mark.asyncio
async def test_pipeline_run_repository_methods_and_tenant_isolation(
    db, tenant_repo, user_repo, pipeline_run_repo
):
    t1, u1, run1 = await _seed_tenant_user_run(
        tenant_repo, user_repo, pipeline_run_repo, api_key="p-t1"
    )
    t2, _u2, run2 = await _seed_tenant_user_run(
        tenant_repo, user_repo, pipeline_run_repo, api_key="p-t2"
    )

    # Isolation boundary: wrong tenant_id must not return another tenant's row.
    assert await pipeline_run_repo.find_by_id_and_tenant(t2.id, run1.id) is None
    assert await pipeline_run_repo.find_by_id_and_tenant(t1.id, run1.id) is not None
    assert await pipeline_run_repo.find_by_id_and_tenant(t1.id, run2.id) is None

    completed_at = datetime.now(timezone.utc)
    updated = await pipeline_run_repo.update_status(
        t1.id,
        run1.id,
        PipelineRunStatus.DISCOVERY,
        completed_at=completed_at,
    )
    assert updated is not None
    assert updated.status == PipelineRunStatus.DISCOVERY
    assert updated.completed_at is not None

    # update_status must also respect tenant isolation
    assert (
        await pipeline_run_repo.update_status(
            t2.id, run1.id, PipelineRunStatus.FAILED
        )
        is None
    )

    t1_runs = await pipeline_run_repo.list_by_tenant(t1.id)
    assert [r.id for r in t1_runs] == [run1.id]


@pytest.mark.asyncio
async def test_agent_step_log_repository_methods(
    db, tenant_repo, user_repo, pipeline_run_repo, agent_step_log_repo
):
    _t, _u, run = await _seed_tenant_user_run(
        tenant_repo, user_repo, pipeline_run_repo, api_key="step-1"
    )

    created = await agent_step_log_repo.bulk_create_for_pipeline(
        run.id,
        [
            {"agent_name": AgentName.DISCOVERY, "status": AgentStepStatus.PENDING},
            {"agent_name": AgentName.ENRICHMENT, "status": AgentStepStatus.PENDING},
        ],
    )
    assert len(created) == 2
    assert [s.agent_name for s in created] == [
        AgentName.DISCOVERY,
        AgentName.ENRICHMENT,
    ]

    now = datetime.now(timezone.utc)
    updated = await agent_step_log_repo.update_status(
        created[0].id,
        AgentStepStatus.DONE,
        started_at=now,
        completed_at=now,
        output={"count": 2},
    )
    assert updated is not None
    assert updated.status == AgentStepStatus.DONE
    assert updated.output == {"count": 2}

    listed = await agent_step_log_repo.list_by_pipeline(run.id)
    assert len(listed) == 2


@pytest.mark.asyncio
async def test_lead_repository_methods(
    db, tenant_repo, user_repo, pipeline_run_repo, lead_repo
):
    t1, _u1, run1 = await _seed_tenant_user_run(
        tenant_repo, user_repo, pipeline_run_repo, api_key="lead-t1"
    )
    t2, _u2, run2 = await _seed_tenant_user_run(
        tenant_repo, user_repo, pipeline_run_repo, api_key="lead-t2"
    )

    leads = await lead_repo.bulk_create_or_update(
        run1.id,
        [
            {
                "company_name": "Alpha",
                "website": "https://alpha.example",
                "tech_stack": ["python"],
                "fit_score": 80,
                "flag": FlagColor.GREEN,
            },
            {
                "company_name": "Beta",
                "website": "https://beta.example",
                "tech_stack": ["go"],
                "fit_score": 50,
                "flag": FlagColor.YELLOW,
            },
        ],
    )
    assert len(leads) == 2

    # Update by website within same pipeline
    updated = await lead_repo.bulk_create_or_update(
        run1.id,
        [
            {
                "company_name": "Alpha Inc",
                "website": "https://alpha.example",
                "tech_stack": ["python", "redis"],
                "fit_score": 90,
                "flag": FlagColor.GREEN,
            }
        ],
    )
    assert len(updated) == 1
    assert updated[0].id == leads[0].id
    assert updated[0].company_name == "Alpha Inc"
    assert updated[0].fit_score == 90

    await lead_repo.create(
        pipeline_run_id=run2.id,
        company_name="Other Tenant Lead",
        website="https://other.example",
        tech_stack=[],
        flag=FlagColor.GREEN,
    )

    listed = await lead_repo.list_by_pipeline(run1.id)
    assert len(listed) == 2

    green = await lead_repo.filter_by_flag(t1.id, FlagColor.GREEN)
    assert len(green) == 1
    assert green[0].company_name == "Alpha Inc"

    # Tenant isolation on flag filter
    assert len(await lead_repo.filter_by_flag(t2.id, FlagColor.GREEN)) == 1
    assert len(await lead_repo.filter_by_flag(t1.id, FlagColor.RED)) == 0


@pytest.mark.asyncio
async def test_enrichment_cache_repository_expiry_and_upsert(db, enrichment_cache_repo):
    now = datetime.now(timezone.utc)

    valid = await enrichment_cache_repo.upsert(
        domain="fresh.example",
        enrichment_data={"ok": True},
        expires_at=now + timedelta(days=1),
    )
    assert valid.domain == "fresh.example"

    # Expired row inserted manually — must not be returned by find_valid_by_domain.
    await enrichment_cache_repo.create(
        domain="stale.example",
        enrichment_data={"ok": False},
        expires_at=now - timedelta(hours=1),
    )

    assert await enrichment_cache_repo.find_valid_by_domain("fresh.example") is not None
    assert await enrichment_cache_repo.find_valid_by_domain("stale.example") is None

    upserted = await enrichment_cache_repo.upsert(
        domain="fresh.example",
        enrichment_data={"ok": True, "v": 2},
        expires_at=now + timedelta(days=2),
    )
    assert upserted.id == valid.id
    assert upserted.enrichment_data == {"ok": True, "v": 2}
