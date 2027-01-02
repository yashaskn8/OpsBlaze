"""Fail-closed read and terminal-resume controls for persisted simulator pairs."""

from uuid import UUID

import pytest
from sqlalchemy import select

from backend.experiments.replay import create_pair, pair_report, resume_pair, start_pair
from backend.models import ReplayArm, ReplayExperiment


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation", ["false_oracle", "trace", "missing_arm", "digest", "status"]
)
async def test_corrupted_complete_pair_never_presents_a_trusted_result(
    sessions_fixture, mutation
):
    async with sessions_fixture() as session:
        experiment = await create_pair(session, "tenant", "false-ack-v1", 42)
    async with sessions_fixture.begin() as session:
        row = await session.get(ReplayExperiment, experiment.id)
        arm = await session.scalar(
            select(ReplayArm).where(
                ReplayArm.experiment_id == experiment.id,
                ReplayArm.kind == "ADAPTIVE_BASELINE",
            )
        )
        if mutation == "false_oracle":
            arm.oracle_passed = True
            arm.outcome = "VERIFIED"
        elif mutation == "trace":
            arm.trace = []
        elif mutation == "missing_arm":
            await session.delete(arm)
        elif mutation == "digest":
            row.fixture_digest = "0" * 64
        else:
            row.status = "UNRECOGNIZED"
    async with sessions_fixture() as session:
        report = await pair_report(session, "tenant", experiment.id)
        assert report["status"] == "INVALIDATED"
        assert report["invalidation_reason"]
        assert all(a["oracle_passed"] is not True for a in report["arms"])
    async with sessions_fixture() as session:
        persisted = await session.get(ReplayExperiment, experiment.id)
        assert persisted.status == (
            "UNRECOGNIZED" if mutation == "status" else "COMPLETE"
        )
    async with sessions_fixture() as session:
        resumed = await resume_pair(session, "tenant", experiment.id)
        assert resumed.status == "INVALIDATED"
    async with sessions_fixture() as session:
        persisted = await session.get(ReplayExperiment, experiment.id)
        assert persisted.status == "INVALIDATED"


@pytest.mark.asyncio
async def test_valid_complete_and_partial_pairs_keep_their_read_semantics(
    sessions_fixture,
):
    async with sessions_fixture() as session:
        complete = await create_pair(session, "tenant", "recoverable-v1", 0)
        pending = await start_pair(
            session, "tenant", "recoverable-v1", 1, initial_arms=0
        )
        partial = await start_pair(
            session, "tenant", "already-healthy-v1", 2, initial_arms=1
        )
    async with sessions_fixture() as session:
        for exp, status, count in (
            (complete, "COMPLETE", 2),
            (pending, "PENDING", 0),
            (partial, "RUNNING", 1),
        ):
            out = await pair_report(session, "tenant", exp.id)
            assert out["status"] == status and len(out["arms"]) == count
            assert await pair_report(session, "other", exp.id) is None


@pytest.mark.asyncio
async def test_history_and_detail_share_revalidated_snapshot_and_never_write(
    sessions_fixture,
):
    from sqlalchemy import event

    from backend.experiments.replay import list_pair_reports_page

    async with sessions_fixture() as session:
        bad = await create_pair(session, "tenant", "false-ack-v1", 42)
        valid = await create_pair(session, "tenant", "recoverable-v1", 2)
        await create_pair(session, "other", "recoverable-v1", 2)
    async with sessions_fixture.begin() as session:
        arm = await session.scalar(
            select(ReplayArm).where(
                ReplayArm.experiment_id == bad.id, ReplayArm.kind == "RUNBOOK"
            )
        )
        arm.outcome = "VERIFIED"
        arm.oracle_passed = True
    engine = sessions_fixture.kw["bind"].sync_engine
    reads = []

    def count_read(_conn, _cursor, statement, _parameters, _context, _executemany):
        reads.append(statement)

    event.listen(engine, "before_cursor_execute", count_read)
    try:
        async with sessions_fixture() as session:
            first, cursor = await list_pair_reports_page(session, "tenant", limit=1)
            assert len(first) == 1 and cursor and len(reads) == 1
            second, end = await list_pair_reports_page(
                session, "tenant", cursor=UUID(cursor), limit=1
            )
            assert len(second) == 1 and end is None and len(reads) == 2
    finally:
        event.remove(engine, "before_cursor_execute", count_read)
    data = {r["id"]: r for r in first + second}
    assert set(data) == {str(bad.id), str(valid.id)}
    assert data[str(bad.id)]["status"] == "INVALIDATED"
    assert data[str(bad.id)]["integrity_status"] == "WITHHELD"
    assert all(
        a["oracle_passed"] is None
        and a["probe_cost"] is None
        and a["virtual_time"] is None
        and a["trace"] == []
        for a in data[str(bad.id)]["arms"]
    )
    assert data[str(valid.id)]["status"] == "COMPLETE"
    async with sessions_fixture() as session:
        assert (await session.get(ReplayExperiment, bad.id)).status == "COMPLETE"


@pytest.mark.asyncio
async def test_api_history_report_and_terminal_resume_agree(sessions_fixture):
    from httpx import ASGITransport, AsyncClient

    from backend.api import app
    from backend.database import get_session
    from backend.settings import Settings, get_settings

    async with sessions_fixture() as session:
        exp = await create_pair(session, "tenant-api", "false-ack-v1", 42)
    async with sessions_fixture.begin() as session:
        row = await session.scalar(
            select(ReplayArm).where(
                ReplayArm.experiment_id == exp.id, ReplayArm.kind == "ADAPTIVE_BASELINE"
            )
        )
        row.oracle_passed = True
        row.outcome = "VERIFIED"

    async def override_session():
        async with sessions_fixture() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: Settings(
        local_token="replay-fixture-token"
    )
    try:
        headers = {
            "X-Tenant-Id": "tenant-api",
            "X-OpsBlaze-Token": "replay-fixture-token",
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            listing = await client.get("/v1/experiments", headers=headers)
            assert listing.status_code == 200
            listed = listing.json()["records"][0]
            detail = await client.get(
                f"/v1/experiments/{exp.id}/results", headers=headers
            )
            assert detail.status_code == 200
            assert listed["status"] == detail.json()["status"] == "INVALIDATED"
            assert listed["invalidation_reason"] == detail.json()["invalidation_reason"]
            assert all(a["oracle_passed"] is None for a in detail.json()["arms"])
            other = await client.get(
                f"/v1/experiments/{exp.id}/results",
                headers={**headers, "X-Tenant-Id": "other"},
            )
            assert other.status_code == 404
            for seed in (True, "42", 1.5):
                invalid = await client.post(
                    "/v1/experiments",
                    headers=headers,
                    json={"fixture_id": "recoverable-v1", "seed": seed},
                )
                assert invalid.status_code == 422
            resumed = await client.post(
                f"/v1/experiments/{exp.id}/resume", headers=headers
            )
            assert (
                resumed.status_code == 202 and resumed.json()["status"] == "INVALIDATED"
            )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_unexpected_arm_is_detected_without_projecting_its_raw_contents(
    sessions_fixture,
):
    from uuid import uuid4

    from backend.experiments.replay import list_pair_reports_page

    async with sessions_fixture() as session:
        exp = await create_pair(session, "tenant-extra", "recoverable-v1", 42)
    async with sessions_fixture.begin() as session:
        # More than two stored arms is not part of the paired contract. The
        # read joins only the official arms and checks existence separately.
        for i in range(5):
            session.add(
                ReplayArm(
                    id=uuid4(),
                    experiment_id=exp.id,
                    kind=f"UNEXPECTED_{i}",
                    namespace="untrusted",
                    virtual_time=999,
                    probe_cost=999,
                    outcome="VERIFIED",
                    oracle_passed=True,
                    trace=[{"untrusted": "unexpected"}],
                )
            )
    async with sessions_fixture() as session:
        report = await pair_report(session, "tenant-extra", exp.id)
        page, _ = await list_pair_reports_page(session, "tenant-extra")
        assert page[0] == report
        assert report["status"] == "INVALIDATED"
        assert report["invalidation_reason"] == "STORED_ARM_MISMATCH"
        assert report["unexpected_arm_present"] is True
        assert report["observed_arm_count"] == 2
        assert {arm["kind"] for arm in report["arms"]} == {
            "RUNBOOK",
            "ADAPTIVE_BASELINE",
        }
        assert all(
            arm["trace"] == [] and arm["oracle_passed"] is None
            for arm in report["arms"]
        )
    async with sessions_fixture() as session:
        result = await resume_pair(session, "tenant-extra", exp.id)
        assert result.status == "INVALIDATED"
        assert result.invalidation_reason == "STORED_ARM_MISMATCH"
