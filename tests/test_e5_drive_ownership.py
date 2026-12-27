"""Durable E5 dispatch ownership/resource contracts, not native efficacy evidence."""
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import event, select, update

from backend.benchmarks import paired_simulator as driver
from backend.models import Incident, OutboxEntry
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.mark.asyncio
@pytest.mark.parametrize("older_neighbor", [False, True], ids=["already-delivered", "same-tenant-neighbor"])
async def test_drive_only_claims_trial_work_once_while_projection_lags(
    sessions_fixture, monkeypatch, older_neighbor,
):
    sessions = sessions_fixture
    tenant = "e5-lab"
    outsider = None
    if older_neighbor:
        async with sessions() as session:
            outsider = await admit_incident(session, tenant, "other", IncidentCreate(target_id="other"))
    async with sessions() as session:
        incident = await admit_incident(session, tenant, "trial", IncidentCreate(target_id="trial"))

    client = Mock()
    handle = Mock(result=AsyncMock(return_value="NEEDS_REVIEW"))
    client.get_workflow_handle.return_value = handle
    client.start_workflow = AsyncMock()
    real_dispatch = driver.dispatch_once
    attempts = 0

    async def counted_dispatch(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return await real_dispatch(*args, **kwargs)

    async def run_one(_sessions, _prefix, *, drive_trial):
        await drive_trial(tenant, incident.id, "ADAPTIVE")
        return {}

    monkeypatch.setattr(driver, "dispatch_once", counted_dispatch)
    monkeypatch.setattr(driver, "get_session_maker", lambda: sessions)
    monkeypatch.setattr(driver, "run_e5_paired_recovery_cost", run_one)
    # A workflow may have started before its first activity projects state.
    # Advance using observed DB reads, not timing, and never alter a lease or ACK.
    engine = sessions.kw["bind"].sync_engine
    polls = 0

    def advance_projection(conn, cursor, statement, parameters, context, executemany):
        nonlocal polls
        if statement.startswith("SELECT incident.status_projection, incident_plan.id, incident_plan.version"):
            polls += 1
            if polls == 6:
                conn.execute(update(Incident).where(Incident.id == incident.id)
                             .values(status_projection="NEEDS_REVIEW"))

    event.listen(engine, "before_cursor_execute", advance_projection)
    reviewer = AsyncMock()
    try:
        await driver.run_e5_with_temporal(client, tenant, review_requested=reviewer)
    finally:
        event.remove(engine, "before_cursor_execute", advance_projection)

    async with sessions() as session:
        entries = {row.incident_id: row for row in await session.scalars(select(OutboxEntry))}
    assert entries[incident.id].delivered_at is not None
    if outsider is not None:
        assert entries[outsider.id].delivered_at is None and entries[outsider.id].attempt == 0
    assert [call.kwargs["id"] for call in client.start_workflow.await_args_list] == [
        driver.workflow_id(tenant, incident.id)
    ]
    assert attempts == 1, f"{attempts} real dispatch calls over {polls} projection reads for one due intent"
    reviewer.assert_not_awaited()
    handle.result.assert_awaited_once()


@pytest.mark.asyncio
async def test_scoped_claim_requires_own_tenant_and_cannot_shorten_current_lease(sessions_fixture):
    from backend.workers.outbox import claim_intent

    sessions = sessions_fixture
    async with sessions() as session:
        incident = await admit_incident(session, "a", "trial", IncidentCreate(target_id="one"))
    with pytest.raises(ValueError, match="requires a tenant"):
        await claim_intent(sessions, incident_filter=incident.id)
    assert await claim_intent(sessions, tenant_filter="b", incident_filter=incident.id) is None
    first = await claim_intent(sessions, tenant_filter="a", incident_filter=incident.id)
    assert first is not None and first[2] == str(incident.id)
    assert await claim_intent(sessions, tenant_filter="a", incident_filter=incident.id) is None
    async with sessions() as session:
        entry = await session.get(OutboxEntry, first[0])
        assert entry.attempt == 1 and entry.delivered_at is None


@pytest.mark.asyncio
async def test_dependency_timeout_is_not_mislabeled_as_trial_deadline(sessions_fixture, monkeypatch):
    sessions = sessions_fixture
    async with sessions() as session:
        incident = await admit_incident(session, "a", "terminal", IncidentCreate(target_id="one"))
    async with sessions.begin() as session:
        await session.execute(update(Incident).where(Incident.id == incident.id)
                              .values(status_projection="NEEDS_REVIEW"))

    async def run_one(_sessions, _prefix, *, drive_trial):
        await drive_trial("a", incident.id, "FIXED_RUNBOOK")

    monkeypatch.setattr(driver, "get_session_maker", lambda: sessions)
    monkeypatch.setattr(driver, "run_e5_paired_recovery_cost", run_one)
    error = TimeoutError("upstream workflow result was not available")
    client = Mock()
    client.get_workflow_handle.return_value.result = AsyncMock(side_effect=error)
    reviewer = AsyncMock()
    with pytest.raises(TimeoutError) as raised:
        await driver.run_e5_with_temporal(client, "lab", review_requested=reviewer)
    assert raised.value is error
    reviewer.assert_not_awaited()
