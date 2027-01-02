"""A workflow cannot claim a result that its durable projection refused."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from backend.models import Incident, UIEvent
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workflows import activities, incident


@pytest.mark.asyncio
@pytest.mark.parametrize("checkpoint,existing,expected,allowed_calls", [
    ("before_investigating", "VERIFIED", "VERIFIED", "none"),
    ("before_investigating", "FAILED", "FAILED", "none"),
    ("before_investigating", "NEEDS_REVIEW", "NEEDS_REVIEW", "none"),
    ("before_investigating", "AWAITING_APPROVAL", "PROJECTION_CONFLICT", "none"),
    ("route_handoff", "FAILED", "FAILED", "route"),
    ("inspection_abstained", "VERIFIED", "VERIFIED", "inspect"),
    ("before_effect", "AWAITING_APPROVAL", "PROJECTION_CONFLICT", "inspect"),
    ("after_effect", "NEEDS_REVIEW", "NEEDS_REVIEW", "effect"),
    ("stale_cancel", "PLAN_DECIDED", "PROJECTION_CONFLICT", "none"),
])
async def test_workflow_reports_actual_terminal_or_conflict(
    sessions_fixture, monkeypatch, checkpoint, existing, expected, allowed_calls,
):
    """Run real projection/activity orchestration against a disposable store.

    Controlled pre-existing states simulate a superseding durable transition;
    activities that read or apply effects are stubs, never external calls.
    """
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(session, "tenant", f"receipt-{checkpoint}", IncidentCreate(target_id="checkout"))
    logical = incident.IncidentWorkflow()
    calls = []
    expected_effect_calls = int(allowed_calls == "effect")

    async def supersede(state):
        async with sessions_fixture() as session, session.begin():
            await session.execute(update(Incident).where(Incident.id == row.id).values(
                status_projection=state, status_version=Incident.status_version + 1,
                phase_entered_at=datetime.now(UTC),
            ))

    if checkpoint in {"before_investigating", "stale_cancel"}:
        await supersede(existing)
    if checkpoint == "stale_cancel":
        logical.request_cancel()

    async def execute(name, *, args, **kwargs):
        calls.append(name)
        if name == "project_incident_status":
            return await activities.project_incident_status(*args)
        if name == "select_incident_route":
            if checkpoint == "route_handoff":
                await supersede(existing)
            if checkpoint in {"route_handoff", "before_investigating"}:
                return "HANDOFF"
            return "RUNBOOK"
        if name == "inspect_incident_read_only":
            if checkpoint == "inspection_abstained":
                await supersede(existing)
                return "ABSTAINED"
            return "SIMULATOR_REVIEW_REQUIRED"
        if name == "apply_approved_simulator_plan":
            if checkpoint == "after_effect":
                await supersede(existing)
            return "VERIFIED"
        raise AssertionError(name)

    async def wait_condition(predicate):
        if checkpoint == "after_effect":
            await supersede("PLAN_DECIDED")
        logical.plan_decided("synthetic-plan", True)
        assert predicate()

    monkeypatch.setattr(incident.workflow, "execute_activity", execute)
    monkeypatch.setattr(incident.workflow, "wait_condition", wait_condition)
    result = await logical.run("tenant", str(row.id))
    async with sessions_fixture() as session:
        durable = await session.get(Incident, row.id)
        kinds = list(await session.scalars(
            select(UIEvent.kind).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
    assert result == expected
    assert durable.status_projection == existing
    assert calls.count("apply_approved_simulator_plan") == expected_effect_calls
    assert calls.count("select_incident_route") == int(allowed_calls != "none")
    assert calls.count("inspect_incident_read_only") == int(allowed_calls in {"inspect", "effect"})
    assert not any(kind in {"VERIFIED", "FAILED", "CANCELLED", "NEEDS_REVIEW"} for kind in kinds)


@pytest.mark.asyncio
@pytest.mark.parametrize("next_state,decision", [("PLAN_DECIDED", "approve"), ("REVIEW_ACKNOWLEDGED", "ack")])
async def test_lost_awaiting_approval_ack_allows_legitimate_superseding_decision(
    sessions_fixture, monkeypatch, next_state, decision,
):
    """A valid operator decision may commit between projection and retry."""
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(session, "tenant", f"superseded-{decision}", IncidentCreate(target_id="checkout"))
    logical = incident.IncidentWorkflow()

    async def execute(name, *, args, **kwargs):
        if name == "project_incident_status":
            if args[2] == "AWAITING_APPROVAL":
                await activities.project_incident_status(*args)
                async with sessions_fixture() as session, session.begin():
                    await session.execute(update(Incident).where(Incident.id == row.id).values(
                        status_projection=next_state, status_version=Incident.status_version + 1,
                    ))
                return await activities.project_incident_status(*args)
            return await activities.project_incident_status(*args)
        if name == "select_incident_route":
            return "RUNBOOK"
        if name == "inspect_incident_read_only":
            return "SIMULATOR_REVIEW_REQUIRED"
        if name == "apply_approved_simulator_plan" and decision == "approve":
            return "VERIFIED"
        raise AssertionError(name)

    async def wait_condition(predicate):
        if decision == "approve":
            logical.plan_decided("synthetic-approved", True)
        else:
            logical.acknowledge_review()
        assert predicate()

    monkeypatch.setattr(incident.workflow, "execute_activity", execute)
    monkeypatch.setattr(incident.workflow, "wait_condition", wait_condition)
    expect = "VERIFIED" if decision == "approve" else "NEEDS_REVIEW"
    assert await logical.run("tenant", str(row.id)) == expect
    async with sessions_fixture() as session:
        durable = await session.get(Incident, row.id)
        kinds = list(await session.scalars(
            select(UIEvent.kind).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
    assert durable.status_projection == expect
    assert kinds.count("AWAITING_APPROVAL") == 1
    assert kinds.count(expect) == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_native_uncommitted_approval_signal_never_schedules_effect(sessions_fixture, monkeypatch):
    """Actual local Temporal: a stale approval signal is not a durable plan decision."""
    import asyncio
    from datetime import timedelta
    from uuid import uuid4

    from temporalio import activity
    from temporalio.service import RPCError
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from backend.models import OutboxEntry
    from backend.workers.dispatcher import deliver_intent, workflow_id
    from backend.workers.reconciler import compare_temporal_projection
    from backend.workflows.replay_completion import validate_completion

    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(
            session, "tenant", "native-uncommitted-approval", IncidentCreate(target_id="checkout")
        )
    applied = []

    @activity.defn(name="select_incident_route")
    async def route(tenant_id: str, incident_id: str) -> str:
        return "RUNBOOK"

    @activity.defn(name="inspect_incident_read_only")
    async def inspect(tenant_id: str, incident_id: str) -> str:
        return "SIMULATOR_REVIEW_REQUIRED"

    @activity.defn(name="apply_approved_simulator_plan")
    async def apply(tenant_id: str, incident_id: str, plan_id: str) -> str:
        applied.append(plan_id)
        return "DENIED"

    async with await WorkflowEnvironment.start_local() as env:
        queue = f"projection-receipt-{uuid4()}"
        async with Worker(
            env.client, task_queue=queue, workflows=[incident.IncidentWorkflow],
            activities=[activities.project_incident_status, route, inspect, apply],
        ):
            handle = await env.client.start_workflow(
                incident.IncidentWorkflow.run, args=["tenant", str(row.id)],
                id=workflow_id("tenant", row.id), task_queue=queue,
            )
            # Intentionally no corresponding durable plan/grant decision.
            await handle.signal(incident.IncidentWorkflow.plan_decided, args=[str(uuid4()), True])
            assert await asyncio.wait_for(handle.result(), timeout=15) == "PROJECTION_CONFLICT"
            history = await handle.fetch_history()
            # Neither terminal-result-specific dispatcher fallback may treat
            # an explicit conflict as a delivered terminal intervention.
            for kind in ("CANCEL_WORKFLOW", "OPERATOR_HANDOFF"):
                with pytest.raises(RPCError):
                    await deliver_intent(env.client, (1, "tenant", str(row.id), kind, None))
            # Nor can the exact completion validator promote it to a synthetic
            # qualified approval history.
            with pytest.raises(ValueError, match="result does not match"):
                validate_completion(f"replay-approve-{uuid4()}", history.events)
            old = datetime.now(UTC) - timedelta(hours=2)
            async with sessions_fixture() as session, session.begin():
                current = await session.get(Incident, row.id)
                current.phase_entered_at = old
                start = await session.scalar(select(OutboxEntry).where(
                    OutboxEntry.incident_id == row.id, OutboxEntry.kind == "START_WORKFLOW",
                ))
                start.delivered_at = old
            # A closed workflow waiting for approval is visible to the real
            # read-only recovery inspection, not lost among normal waits.
            report = await compare_temporal_projection(sessions_fixture, env.client, stale_seconds=30)
            assert len(report) == 1
            assert report[0]["reason"] == "PROJECTION_LAGS_TERMINAL_HISTORY"
            assert report[0]["safe_action"] == "INSPECT_ONLY"
    await Replayer(workflows=[incident.IncidentWorkflow]).replay_workflow(history)
    assert not applied
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        assert current.status_projection == "AWAITING_APPROVAL"
        kinds = list(await session.scalars(
            select(UIEvent.kind).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
        assert kinds == ["ADMITTED", "INVESTIGATING", "AWAITING_APPROVAL"]


@pytest.mark.asyncio
@pytest.mark.parametrize("temporal_state,expected", [
    ("COMPLETED", "PROJECTION_LAGS_TERMINAL_HISTORY"),
    ("RUNNING", None),
])
async def test_reconciler_distinguishes_orphaned_approval_wait_from_normal_wait(
    sessions_fixture, temporal_state, expected,
):
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.models import OutboxEntry
    from backend.workers.reconciler import compare_temporal_projection

    async with sessions_fixture() as session:
        row = await admit_incident(session, "tenant", "aged-approval", IncidentCreate(target_id="checkout"))
    old = datetime.now(UTC) - timedelta(hours=2)
    async with sessions_fixture() as session, session.begin():
        current = await session.get(Incident, row.id)
        current.status_projection = "AWAITING_APPROVAL"
        current.phase_entered_at = old
        intent = await session.scalar(select(OutboxEntry).where(OutboxEntry.incident_id == row.id))
        intent.delivered_at = old
    client = Mock()
    handle = AsyncMock()
    client.get_workflow_handle.return_value = handle
    handle.describe.return_value = SimpleNamespace(
        id=f"opsblaze/tenant/{row.id}", workflow_type="IncidentWorkflow", status=temporal_state,
    )
    report = await compare_temporal_projection(sessions_fixture, client, stale_seconds=30)
    if expected is None:
        assert report == []
    else:
        assert len(report) == 1
        assert report[0]["reason"] == expected
        assert report[0]["safe_action"] == "INSPECT_ONLY"
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        assert current.status_projection == "AWAITING_APPROVAL"
        assert current.status_version == 1


@pytest.mark.asyncio
async def test_approval_waits_do_not_crowd_out_stuck_incidents(sessions_fixture):
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.models import OutboxEntry
    from backend.workers.reconciler import compare_temporal_projection

    ids = {}
    for state, age in (("AWAITING_APPROVAL", 60), ("EXECUTING", 10)):
        async with sessions_fixture() as session:
            row = await admit_incident(session, "tenant", f"priority-{state}", IncidentCreate(target_id="checkout"))
        ids[state] = row.id
        old = datetime.now(UTC) - timedelta(minutes=age)
        async with sessions_fixture() as session, session.begin():
            current = await session.get(Incident, row.id)
            current.status_projection = state
            current.phase_entered_at = old
            intent = await session.scalar(select(OutboxEntry).where(OutboxEntry.incident_id == row.id))
            intent.delivered_at = old
    client = Mock()

    def get_handle(wid):
        result = AsyncMock()
        result.describe.return_value = SimpleNamespace(
            id=wid, workflow_type="IncidentWorkflow", status="COMPLETED",
        )
        return result

    client.get_workflow_handle.side_effect = get_handle
    report = await compare_temporal_projection(sessions_fixture, client, stale_seconds=30, limit=1)
    assert [item["incident_id"] for item in report] == [str(ids["EXECUTING"])]
    assert client.get_workflow_handle.call_count == 1
