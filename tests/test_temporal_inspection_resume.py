"""Resume a real, read-only activity after its committed result was not delivered."""
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select
from temporalio.testing import ActivityEnvironment

from backend.evaluation.local_benchmarks import _ensure_target
from backend.investigator import baseline
from backend.models import (
    ApprovalGrant,
    EffectReceipt,
    HypothesisStep,
    IncidentPlan,
    ProbeCall,
)
from backend.routing.decision import select_route
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.workflows import activities


@pytest.mark.asyncio
async def test_retry_reuses_only_a_fully_valid_durable_review_result(sessions_fixture, monkeypatch, record_property):
    await _assert_resume_contract(sessions_fixture, monkeypatch, record_property)


@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_postgres_retry_reuses_durable_review_without_reentering_probes(
    native_sessions_fixture, monkeypatch, record_property,
):
    await _assert_resume_contract(native_sessions_fixture, monkeypatch, record_property)


async def _assert_resume_contract(sessions, monkeypatch, record_property):
    tenant = "inspection-resume-" + uuid4().hex[:12]
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions)
    await _ensure_target(sessions, tenant, "target", healthy=False, version=3)
    async with sessions() as session:
        inc = await admit_incident(session, tenant, "trial", IncidentCreate(target_id="target"))
    route = await select_route(sessions, tenant, inc.id, strategy_mode="FIXED_RUNBOOK")
    assert route.route == "RUNBOOK"
    env = ActivityEnvironment()
    await env.run(activities.project_incident_status, tenant, str(inc.id), "INVESTIGATING")
    assert await env.run(activities.inspect_incident_read_only, tenant, str(inc.id)) == "SIMULATOR_REVIEW_REQUIRED"
    async with sessions() as session:
        plan = await session.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
        assert plan is not None and plan.status == "PROPOSED"

    prior_probe = baseline.invoke_probe
    probe_calls = []
    async def count_probe(*args, **kwargs):
        probe_calls.append(args[4])
        return await prior_probe(*args, **kwargs)
    monkeypatch.setattr(baseline, "invoke_probe", count_probe)
    statements = []
    def count_sql(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement.split(maxsplit=1)[0])
    engine = sessions.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", count_sql)
    env.info = replace(env.info, attempt=2)
    try:
        result = await env.run(activities.inspect_incident_read_only, tenant, str(inc.id))
    finally:
        event.remove(engine, "before_cursor_execute", count_sql)
    record_property("retry_sql_statements", len(statements))
    record_property("retry_probe_calls", len(probe_calls))
    assert result == "SIMULATOR_REVIEW_REQUIRED"
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == inc.id)) == 2
        assert await session.scalar(select(func.count()).select_from(ApprovalGrant).where(ApprovalGrant.tenant_id == tenant)) == 0
        assert await session.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == inc.id)) == 0
    assert not probe_calls, f"committed review replay reentered {probe_calls} using {len(statements)} statements"


@pytest.mark.asyncio
async def test_resume_refuses_changed_scope_evidence_policy_and_status(sessions_fixture, monkeypatch):
    from backend.models import Incident, PolicyAssignment
    from backend.plan_evidence import (
        current_plan_evidence_is_intact,
        resume_committed_inspection,
    )

    sessions = sessions_fixture
    tenant = "resume-guards"
    monkeypatch.setattr(activities, "get_session_maker", lambda: sessions)
    await _ensure_target(sessions, tenant, "target", healthy=False, version=2)
    async with sessions() as session:
        inc = await admit_incident(session, tenant, "guard", IncidentCreate(target_id="target"))
    await select_route(sessions, tenant, inc.id, strategy_mode="FIXED_RUNBOOK")
    env = ActivityEnvironment()
    await env.run(activities.project_incident_status, tenant, str(inc.id), "INVESTIGATING")
    env.info = replace(env.info, attempt=2)
    # Partial attempt: there was no final receipt. The normal investigation still runs.
    assert await env.run(activities.inspect_incident_read_only, tenant, str(inc.id)) == "SIMULATOR_REVIEW_REQUIRED"

    async with sessions() as session:
        assert await resume_committed_inspection(session, tenant, uuid4()) is None
        assert await resume_committed_inspection(session, "wrong", inc.id) is None
        assert await resume_committed_inspection(session, tenant, inc.id) == "SIMULATOR_REVIEW_REQUIRED"
    for category in ("workflow already cancelled", "policy changed", "evidence snapshot malformed", "wrong step"):
        async with sessions() as session:
            plan = await session.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
            if category == "workflow already cancelled":
                incident = await session.get(Incident, inc.id)
                incident.status_projection = "CANCEL_REQUESTED"
            elif category == "policy changed":
                pin = await session.get(PolicyAssignment, (tenant, inc.id))
                pin.policy_id = "changed-policy"
            elif category == "wrong step":
                step = await session.scalar(select(HypothesisStep).where(
                    HypothesisStep.incident_id == inc.id, HypothesisStep.step_no == 2))
                step.decision = "ABSTAINED"
            else:
                plan.evidence_ids = [{}, {}]
                assert not await current_plan_evidence_is_intact(session, plan)
            await session.flush()
            assert await resume_committed_inspection(session, tenant, inc.id) == "ABSTAINED"
            await session.rollback()
