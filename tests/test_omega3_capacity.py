"""Deterministic interleavings on disposable PostgreSQL, never the development DB."""

import asyncio
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.schemas import IncidentCreate
from backend.services import (
    IdempotencyConflict,
    RateLimited,
    _pg_rebalance_and_init,
    admit_incident,
)
from backend.settings import Settings

pytestmark = pytest.mark.pg_e2e


async def _submit(sessions, key, tenant="alpha", target="svc", limit=13):
    async with sessions() as s:
        return await admit_incident(
            s,
            tenant,
            key,
            IncidentCreate(target_id=target),
            settings=Settings(
                max_active_incidents_global=limit,
                max_active_incidents_per_tenant=7,
                admission_limit_per_minute=200,
            ),
        )


async def _check(s, count):
    actual = (
        await s.execute(
            text("""
        SELECT tenant_id, admission_shard_id(id) FROM incident
        WHERE status_projection IN ('DISPATCH_PENDING','INVESTIGATING','AWAITING_APPROVAL',
                                     'PLAN_DECIDED','EXECUTING','CANCEL_REQUESTED','REVIEW_ACKNOWLEDGED')
    """)
        )
    ).all()
    assert len(actual) == count
    tenants = dict(
        (await s.execute(text("SELECT tenant_id, active_count FROM admission_tenant_active"))).all()
    )
    shards = dict(
        (await s.execute(text("SELECT shard_id, active_count FROM admission_capacity_shard"))).all()
    )
    assert len(shards) == 8
    assert all(t in tenants for t, _ in actual)
    for tenant, active in tenants.items():
        assert active == sum(t == tenant for t, _ in actual)
    for shard, active in shards.items():
        assert active == sum(i == shard for _, i in actual)


@pytest.mark.parametrize("same_tenant", [False, True])
async def test_rebalance_waits_for_completion_before_counting(native_sessions_fixture, same_tenant):
    sessions = native_sessions_fixture
    inc = await _submit(sessions, "first")
    async with sessions() as reb, sessions() as writer:
        pid = await reb.scalar(text("SELECT pg_backend_pid()"))
        await writer.execute(
            text("UPDATE incident SET status_projection='NEEDS_REVIEW' WHERE id=:id"), {"id": inc.id}
        )
        task = asyncio.create_task(
            _pg_rebalance_and_init(
                reb,
                tenant_id="alpha" if same_tenant else "beta",
                incident_id=uuid4(),
                global_limit=13,
                tenant_limit=7,
            )
        )
        try:
            async with asyncio.timeout(5):
                while not await writer.scalar(text("SELECT cardinality(pg_blocking_pids(:p))"), {"p": pid}):
                    await asyncio.sleep(0.01)
        finally:
            await writer.commit()
            await task
        await reb.commit()
        await _check(reb, 0)


async def test_trigger_refuses_underflow_and_rollback(native_sessions_fixture):
    sessions = native_sessions_fixture
    inc = await _submit(sessions, "one")
    async with sessions() as s:
        with pytest.raises(IntegrityError):
            async with s.begin():
                await s.execute(text("UPDATE admission_tenant_active SET active_count=0"))
                await s.execute(text("UPDATE incident SET status_projection='NEEDS_REVIEW'"))
        await _check(s, 1)
        for state in ("PLAN_DECIDED", "EXECUTING"):
            await s.execute(text("UPDATE incident SET status_projection=:state"), {"state": state})
            await _check(s, 1)
        await s.execute(text("UPDATE incident SET status_projection='NEEDS_REVIEW'"))
        await _check(s, 0)
        await s.execute(
            text("UPDATE incident SET status_projection='INVESTIGATING' WHERE id=:id"), {"id": inc.id}
        )
        await _check(s, 1)


async def test_saturation_idempotency_and_limit_reduction(native_sessions_fixture):
    sessions = native_sessions_fixture
    results = await asyncio.gather(*(_submit(sessions, "one") for _ in range(12)))
    assert len({r.id for r in results}) == 1
    with pytest.raises(IdempotencyConflict):
        await _submit(sessions, "one", target="other")
    results = await asyncio.gather(
        *(_submit(sessions, str(i), f"t{i % 5}") for i in range(48)), return_exceptions=True
    )
    assert sum(isinstance(r, RateLimited) for r in results) == 36
    assert all(isinstance(r, RateLimited) or hasattr(r, "id") for r in results)
    assert await _submit(sessions, "one", limit=2)
    with pytest.raises(RateLimited):
        await _submit(sessions, "shrink", limit=2)
    async with sessions() as s:
        await _check(s, 13)
        for sql in (
            "SELECT count(*) FROM outbox",
            "SELECT sum(accepted) FROM admission_usage",
            "SELECT sum(quota) FROM admission_capacity_shard",
        ):
            assert await s.scalar(text(sql)) == 13


async def test_populated_upgrade_downgrade_and_grants(native_sessions_fixture):
    from backend.models import Incident

    def migrate(*args):
        assert os.environ.get("OPSBLAZE_TEST_ISOLATED_PG") == "1"
        subprocess.run([sys.executable, "-m", "alembic", *args], check=True, timeout=90)

    engine = native_sessions_fixture.kw["bind"]
    url = engine.url
    assert url.host == "127.0.0.1" and url.database.startswith("case_")
    await engine.dispose()
    migrate("downgrade", "0064_durable_agentic_defense")
    async with native_sessions_fixture.begin() as s:
        for state in ("DISPATCH_PENDING", "EXECUTING", "PLAN_DECIDED", "VERIFIED"):
            s.add(
                Incident(
                    id=uuid4(),
                    tenant_id="upgrade",
                    client_key=state,
                    request_sha256="a" * 64,
                    target_id="svc",
                    status_projection=state,
                    status_version=1,
                )
            )
    await engine.dispose()
    migrate("upgrade", "0065_admission_capacity_buckets")
    async with native_sessions_fixture() as s:
        # Record the published backfill discrepancy before correction.
        assert await s.scalar(text("SELECT sum(active_count) FROM admission_capacity_shard")) == 1
    await engine.dispose()
    migrate("upgrade", "head")
    migrate("check")
    async with native_sessions_fixture() as s:
        await _check(s, 3)
        for role in ("opsblaze_projector", "opsblaze_monitor_ci"):
            assert not await s.scalar(
                text("""
                SELECT has_table_privilege(CAST(:role AS name), 'admission_capacity_shard',
                                           'SELECT,INSERT,UPDATE,DELETE')
                    OR has_function_privilege(CAST(:role AS name), 'account_incident_capacity()', 'EXECUTE')
            """),
                {"role": role},
            )
    await engine.dispose()
    migrate("downgrade", "0064_durable_agentic_defense")
    migrate("upgrade", "head")
    async with native_sessions_fixture() as s:
        await _check(s, 3)


async def test_hot_tenant_and_callback_rollback(native_sessions_fixture):
    sessions = native_sessions_fixture
    results = await asyncio.gather(*(_submit(sessions, str(i)) for i in range(20)), return_exceptions=True)
    assert sum(isinstance(r, RateLimited) for r in results) == 13
    assert await _submit(sessions, "spare", tenant="other")

    def fail(_incident):
        raise ValueError("reject callback")

    async with sessions() as s:
        with pytest.raises(ValueError, match="reject callback"):
            await admit_incident(
                s, "fresh", "callback", IncidentCreate(target_id="svc"), stage_admission=fail
            )
        await _check(s, 8)
        assert await s.scalar(text("SELECT count(*) FROM outbox")) == 8
        assert await s.scalar(text("SELECT sum(accepted) FROM admission_usage")) == 8
