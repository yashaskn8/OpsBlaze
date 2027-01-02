"""Cancellation accepted in the durable store must win before effect execution."""

import pytest
from sqlalchemy import select

from backend.models import Incident, UIEvent
from backend.schemas import IncidentCreate
from backend.services import admit_incident, request_cancellation
from backend.workflows import activities, incident


@pytest.mark.asyncio
@pytest.mark.parametrize("checkpoint", [
    "initial_projection",
    "route_handoff",
    "inspection_abstained",
    "before_review",
    "before_execution",
])
async def test_durable_cancel_wins_before_late_signal(sessions_fixture, monkeypatch, checkpoint):
    """Run the actual workflow orchestration and real projection transactions.

    Only the Temporal scheduling boundary is simulated: cancellation is committed
    via the service, but its signal is intentionally delayed as it could be when
    the dispatcher is unavailable. Read-only diagnosis/effect calls are stubs.
    """
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(
            session, "tenant", f"cancel-{checkpoint}", IncidentCreate(target_id="checkout")
        )
    logical = incident.IncidentWorkflow()
    calls = []

    async def cancel():
        async with sessions_fixture() as session:
            current = await session.get(Incident, row.id)
            version = current.status_version
        async with sessions_fixture() as session:
            committed = await request_cancellation(session, "tenant", row.id, version)
            assert committed.status_projection == "CANCEL_REQUESTED"

    async def execute(name, *, args, **kwargs):
        calls.append((name, *args[2:]))
        if name == "project_incident_status":
            if args[2] == "INVESTIGATING" and checkpoint == "initial_projection":
                await cancel()
            if args[2] == "EXECUTING" and checkpoint == "before_execution":
                await cancel()
            return await activities.project_incident_status(*args)
        if name == "select_incident_route":
            if checkpoint == "route_handoff":
                await cancel()
                return "HANDOFF"
            return "RUNBOOK"
        if name == "inspect_incident_read_only":
            if checkpoint in {"inspection_abstained", "before_review"}:
                await cancel()
            return "ABSTAINED" if checkpoint == "inspection_abstained" else "SIMULATOR_REVIEW_REQUIRED"
        if name == "apply_approved_simulator_plan":
            # This must never be scheduled after accepted pre-effect cancellation.
            return "DENIED"
        raise AssertionError(name)

    async def wait_condition(predicate):
        # Emulate a stale approval signal, not a fresh service authorization.
        # This makes the historical bug observable without waiting indefinitely.
        logical.plan_decided("stale-plan-id", True)
        assert predicate()

    monkeypatch.setattr(incident.workflow, "execute_activity", execute)
    monkeypatch.setattr(incident.workflow, "wait_condition", wait_condition)
    result = await logical.run("tenant", str(row.id))
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        kinds = list(await session.scalars(
            select(UIEvent.kind).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
    assert result == current.status_projection == "CANCELLED"
    assert kinds.count("CANCEL_REQUESTED") == kinds.count("CANCELLED") == 1
    assert kinds[-2:] == ["CANCEL_REQUESTED", "CANCELLED"]
    assert not any(call[0] == "apply_approved_simulator_plan" for call in calls)
    if checkpoint == "initial_projection":
        assert not any(call[0] == "select_incident_route" for call in calls)


@pytest.mark.asyncio
async def test_cancel_resolution_retry_returns_same_terminal_without_duplicate_event(sessions_fixture, monkeypatch):
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(session, "tenant", "cancel-retry", IncidentCreate(target_id="checkout"))
    async with sessions_fixture() as session:
        await request_cancellation(session, "tenant", row.id, row.status_version)
    first = await activities.project_incident_status("tenant", str(row.id), "NEEDS_REVIEW")
    repeated = await activities.project_incident_status("tenant", str(row.id), "NEEDS_REVIEW")
    foreign = await activities.project_incident_status("foreign", str(row.id), "NEEDS_REVIEW")
    assert first == repeated == "CANCELLED"
    assert foreign is None
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        versions = list(await session.scalars(
            select(UIEvent.projection_version).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
        assert current.status_version == 3
        assert versions == [1, 2, 3]


@pytest.mark.asyncio
async def test_ordinary_handoff_unchanged(sessions_fixture, monkeypatch):
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(session, "tenant", "handoff", IncidentCreate(target_id="checkout"))

    async def execute(name, *, args, **kwargs):
        if name == "project_incident_status":
            return await activities.project_incident_status(*args)
        assert name == "select_incident_route"
        return "HANDOFF"

    monkeypatch.setattr(incident.workflow, "execute_activity", execute)
    assert await incident.IncidentWorkflow().run("tenant", str(row.id)) == "NEEDS_REVIEW"
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        assert current.status_projection == "NEEDS_REVIEW"


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", [
    None, "wrong_workflow", "wrong_type", "not_completed", "missing_run",
    "wrong_terminal_result", "transport_error",
])
async def test_late_cancel_signal_acknowledges_only_exact_completed_cancel(defect):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from temporalio.client import WorkflowExecutionStatus
    from temporalio.service import RPCError, RPCStatusCode

    from backend.workers.dispatcher import deliver_intent, workflow_id

    row_id = uuid4()
    run_id = str(uuid4())
    expected = workflow_id("tenant", row_id)
    initial = AsyncMock()
    bound = AsyncMock()
    initial.signal.side_effect = RPCError(
        "signal not accepted", RPCStatusCode.UNAVAILABLE if defect == "transport_error" else RPCStatusCode.NOT_FOUND, b""
    )
    initial.describe.return_value = SimpleNamespace(
        id="different" if defect == "wrong_workflow" else expected,
        workflow_type="DifferentWorkflow" if defect == "wrong_type" else "IncidentWorkflow",
        status=WorkflowExecutionStatus.RUNNING if defect == "not_completed" else WorkflowExecutionStatus.COMPLETED,
        run_id="" if defect == "missing_run" else run_id,
    )
    bound.result.return_value = "NEEDS_REVIEW" if defect == "wrong_terminal_result" else "CANCELLED"
    client = Mock()
    client.get_workflow_handle.side_effect = lambda wid, **kw: bound if kw.get("run_id") == run_id else initial

    intent = (1, "tenant", str(row_id), "CANCEL_WORKFLOW", None)
    if defect is None:
        await deliver_intent(client, intent)
        bound.result.assert_awaited_once_with(follow_runs=False)
        client.get_workflow_handle.assert_any_call(expected, run_id=run_id)
    else:
        with pytest.raises(RPCError):
            await deliver_intent(client, intent)
        if defect != "wrong_terminal_result":
            bound.result.assert_not_awaited()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_native_delayed_cancel_workflow_projection_and_outbox_replay(sessions_fixture, monkeypatch):
    """Actual local Temporal execution and replay, with a disposable SQLite incident."""
    import asyncio
    from uuid import uuid4

    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from backend.workers.dispatcher import deliver_intent, workflow_id

    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions_fixture)
    async with sessions_fixture() as session:
        row = await admit_incident(
            session, "tenant", "native-delayed-cancel", IncidentCreate(target_id="checkout")
        )
    routing, release = asyncio.Event(), asyncio.Event()

    @activity.defn(name="select_incident_route")
    async def route(tenant_id: str, incident_id: str) -> str:
        routing.set()
        await release.wait()
        return "HANDOFF"

    async with await WorkflowEnvironment.start_local() as env:
        queue = f"cancel-race-{uuid4()}"
        async with Worker(
            env.client, task_queue=queue, workflows=[incident.IncidentWorkflow],
            activities=[activities.project_incident_status, route],
        ):
            handle = await env.client.start_workflow(
                incident.IncidentWorkflow.run, args=["tenant", str(row.id)],
                id=workflow_id("tenant", row.id), task_queue=queue,
            )
            try:
                await asyncio.wait_for(routing.wait(), timeout=10)
                async with sessions_fixture() as session:
                    current = await session.get(Incident, row.id)
                    assert current.status_projection == "INVESTIGATING"
                    version = current.status_version
                async with sessions_fixture() as session:
                    cancelled = await request_cancellation(session, "tenant", row.id, version)
                    assert cancelled.status_projection == "CANCEL_REQUESTED"
            finally:
                release.set()
            assert await asyncio.wait_for(handle.result(), timeout=10) == "CANCELLED"
            # Deliver the actual signal against the already-closed native run.
            await deliver_intent(env.client, (1, "tenant", str(row.id), "CANCEL_WORKFLOW", None))
            history = await handle.fetch_history()
    await Replayer(workflows=[incident.IncidentWorkflow]).replay_workflow(history)
    async with sessions_fixture() as session:
        current = await session.get(Incident, row.id)
        assert current.status_projection == "CANCELLED"
        kinds = list(await session.scalars(
            select(UIEvent.kind).where(UIEvent.incident_id == row.id).order_by(UIEvent.id)
        ))
        assert kinds[-2:] == ["CANCEL_REQUESTED", "CANCELLED"]
        assert kinds.count("CANCELLED") == 1
