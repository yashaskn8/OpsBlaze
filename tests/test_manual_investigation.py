import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from backend.api import app
from backend.database import get_session
from backend.models import (
    EffectReceipt,
    HypothesisStep,
    Incident,
    OutboxEntry,
    ProbeCall,
    SimulatorTarget,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings
from backend.workers.dispatcher import deliver_intent, dispatch_once, workflow_id


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_manual_investigation_dispatches_only_the_current_observation(native_sessions_fixture, monkeypatch):
    from backend.investigator.baseline import inspect
    from backend.workflows.activities import run_manual_investigation
    from backend.workflows.incident import ManualInvestigationWorkflow

    tenant = "manual-" + uuid4().hex[:12]
    queue = "manual-" + uuid4().hex
    settings = Settings(local_token="fixture", temporal_task_queue=queue)
    sessions = native_sessions_fixture
    monkeypatch.setattr("backend.workflows.activities.get_session_maker", lambda: sessions)
    monkeypatch.setattr("backend.workers.dispatcher.get_settings", lambda: settings)

    async with sessions.begin() as session:
        session.add(SimulatorTarget(tenant_id=tenant, target_id="checkout", version=1, healthy=True, last_fence=0))
    async with sessions() as session:
        incident = await admit_incident(session, tenant, "manual-trigger", IncidentCreate(target_id="checkout"))
    assert await inspect(sessions, tenant, incident.id) == "ABSTAINED"
    async with sessions.begin() as session:
        recorded = await session.get(Incident, incident.id)
        recorded.status_projection = "NEEDS_REVIEW"
        start = await session.scalar(select(OutboxEntry).where(OutboxEntry.incident_id == incident.id))
        start.attempt = 1
        start.delivered_at = datetime.now(UTC)

    async def use_store():
        async with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, use_store)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": "fixture"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        path = f"/v1/incidents/{incident.id}/investigate"
        first = (await http.post(path, headers={**headers, "If-Match": "1"})).raise_for_status().json()
        assert (await http.post(path, headers={**headers, "If-Match": "1"})).status_code == 409
        active = (await http.post(path, headers={**headers, "If-Match": "2"})).raise_for_status().json()

    async with await WorkflowEnvironment.start_local(dev_server_startup_timeout=timedelta(seconds=25)) as env:
        async with Worker(env.client, task_queue=queue, workflows=[ManualInvestigationWorkflow],
                          activities=[run_manual_investigation]):
            wid = workflow_id(tenant, incident.id)
            for intent, expected in ((first, "SUPERSEDED"), (active, "OBSERVED")):
                assert await dispatch_once(env.client, sessions, tenant_filter=tenant)
                handle = env.client.get_workflow_handle(f"{wid}/manual/{intent['intent_id']}")
                assert await asyncio.wait_for(handle.result(), timeout=20) == expected
                first_run = (await handle.describe()).run_id
                await deliver_intent(env.client, (intent["intent_id"], tenant, str(incident.id), "MANUAL_INVESTIGATE", None))
                assert (await handle.describe()).run_id == first_run

    async with sessions() as session:
        stored = await session.get(Incident, incident.id)
        calls = (await session.scalars(select(ProbeCall).where(ProbeCall.incident_id == incident.id))).all()
        manual_step = await session.scalar(select(HypothesisStep).where(
            HypothesisStep.incident_id == incident.id, HypothesisStep.step_no == 2,
        ))
        target = await session.get(SimulatorTarget, (tenant, "checkout"))
        assert (stored.probe_used, stored.status_projection) == (2, "NEEDS_REVIEW")
        assert len(calls) == 2 and manual_step.decision == "MANUAL_OBSERVATION_RECORDED"
        assert target.healthy and target.version == 1
        assert await session.scalar(select(EffectReceipt.id).where(EffectReceipt.incident_id == incident.id)) is None
