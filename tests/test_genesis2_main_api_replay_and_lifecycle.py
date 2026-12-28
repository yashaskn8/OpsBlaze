"""A separately controlled main-API replay and lifecycle fault contract."""
from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api import app
from backend.database import get_session
from backend.models import EffectReceipt, ReplayArm
from tests import test_genesis2_main_api_boundaries as shared

HEADERS = shared.HEADERS
OTHER_HEADERS = shared.OTHER_HEADERS
api_client = shared.api_client


@pytest.mark.asyncio
async def test_replay_report_and_resume_use_same_local_fixture_and_do_not_claim_ai_accuracy(api_client, sessions_fixture):
    creation = await api_client.post("/v1/experiments", headers=HEADERS,
                                     json={"fixture_id":"false-ack-v1","seed":71})
    assert creation.status_code == 201 and creation.json()["status"] == "COMPLETE"
    experiment = UUID(creation.json()["id"])
    path = f"/v1/experiments/{experiment}"
    report = await api_client.get(path+"/results",headers=HEADERS)
    assert report.status_code == 200
    data = report.json()
    assert data["fixture_digest"] == creation.json()["fixture_digest"]
    assert data["measured_ai_comparison"] is False
    assert len(data["arms"]) == 2
    assert (await api_client.get(path+"/results",headers=OTHER_HEADERS)).status_code == 404
    assert (await api_client.post(path+"/resume",headers=OTHER_HEADERS)).status_code == 404
    resumed = await api_client.post(path+"/resume",headers=HEADERS)
    assert resumed.status_code == 202 and resumed.json()["status"] == "COMPLETE"
    repeated = await api_client.get(path+"/results",headers=HEADERS)
    assert repeated.json() == data
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(ReplayArm).where(
            ReplayArm.experiment_id == experiment)) == 2
        assert await session.scalar(select(func.count()).select_from(EffectReceipt)) == 0


@pytest.mark.asyncio
async def test_unbound_development_conformance_store_does_not_start_lab_suite(api_client, monkeypatch):
    # Simulate misinitialized database dependency while preserving the actual
    # development operator token and HTTP routing. No real suite can start
    # without its disposable session bind.
    async def unbound_session():
        async with AsyncSession() as session:
            yield session
    monkeypatch.setitem(app.dependency_overrides,get_session,unbound_session)
    result = await api_client.post("/v1/adapters/simulator/conformance/run",headers=HEADERS)
    assert result.status_code == 503 and result.json()["detail"] == "conformance database unavailable"
    assert result.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_readable_routed_receipt_without_direct_session_bind_cannot_reconcile(
    api_client, sessions_fixture, monkeypatch,
):
    # A real SQLAlchemy routed session can read through get_bind() while
    # lacking a direct bind usable by the follow-up isolated adapter session.
    # The API must not infer an alternate route for an uncertain effect.
    from uuid import uuid4
    from sqlalchemy.orm import Session

    inc = await shared.create_incident(api_client,"routed-session-effect")
    effect_id = uuid4()
    async with sessions_fixture.begin() as session:
        session.add(EffectReceipt(id=effect_id,tenant_id=shared.TENANT,incident_id=inc,
            target_id="checkout",adapter_id="simulator",plan_digest="a"*64,permit_digest="b"*64,
            idempotency_key="local-routed-receipt",fence=1,expected_version=1,
            state="UNKNOWN",attempt_count=1))
    engine = sessions_fixture.kw["bind"]
    class RoutedSession(Session):
        def get_bind(self, *args, **kwargs):
            return engine.sync_engine

    async def routed_session():
        async with AsyncSession(sync_session_class=RoutedSession) as session:
            assert session.bind is None
            yield session

    monkeypatch.setitem(app.dependency_overrides,get_session,routed_session)
    result = await api_client.post(f"/v1/effects/{effect_id}/reconcile",headers=HEADERS)
    assert result.status_code == 503 and result.json()["detail"] == "reconciliation database unavailable"
    async with sessions_fixture() as session:
        row = await session.get(EffectReceipt,effect_id)
        assert row.state == "UNKNOWN" and row.attempt_count == 1



@pytest.mark.asyncio
async def test_reconciliation_gateway_conflict_maps_to_409_after_owned_lookup(
    api_client, sessions_fixture, monkeypatch,
):
    # Inject a typed local adapter-boundary conflict, not an actual effect
    # execution. The route conducts the real tenant-scoped receipt lookup
    # and then must reject it rather than exposing an unhandled 500.
    from uuid import uuid4
    from backend.effects.gateway import EffectConflict

    inc = await shared.create_incident(api_client,"gateway-conflict")
    effect_id = uuid4()
    async with sessions_fixture.begin() as session:
        session.add(EffectReceipt(id=effect_id,tenant_id=shared.TENANT,incident_id=inc,
            target_id="checkout",adapter_id="simulator",plan_digest="a"*64,permit_digest="b"*64,
            idempotency_key="local-gateway-conflict",fence=1,expected_version=1,
            state="UNKNOWN",attempt_count=1))
    observed = []
    async def refuse(sessions, adapter, target):
        observed.append(target)
        raise EffectConflict("local reconciliation conflict")
    monkeypatch.setattr("backend.effects.gateway.reconcile_effect",refuse)
    path = f"/v1/effects/{effect_id}/reconcile"
    assert (await api_client.post(path,headers=OTHER_HEADERS)).status_code == 404
    assert not observed
    failure = await api_client.post(path,headers=HEADERS)
    assert failure.status_code == 409 and failure.json()["detail"] == "local reconciliation conflict"
    assert observed == [effect_id]
    async with sessions_fixture() as session:
        row = await session.get(EffectReceipt,effect_id)
        assert row.state == "UNKNOWN" and row.attempt_count == 1


@pytest.mark.asyncio
async def test_refresh_after_capability_revocation_returns_no_new_evidence(api_client, sessions_fixture, monkeypatch):
    from backend.models import Evidence, ProbeCall, SimulatorTarget
    from backend.probes.gateway import invoke_probe

    inc = await shared.create_incident(api_client,"revoked-refresh")
    async with sessions_fixture.begin() as session:
        session.add(SimulatorTarget(tenant_id=shared.TENANT,target_id="checkout",healthy=True,version=1))
    observed = await invoke_probe(sessions_fixture,shared.TENANT,inc,1,"simulator.health")
    assert observed.outcome == "OK" and observed.evidence_id is not None
    path = f"/v1/incidents/{inc}"
    revoked = await api_client.post(path+"/capabilities/simulator.health/revoke",headers=HEADERS)
    assert revoked.status_code == 200
    monkeypatch.setattr("backend.database.get_session_maker",lambda: sessions_fixture)
    denied = await api_client.post(path+f"/evidence/{observed.evidence_id}/refresh",headers=HEADERS)
    assert denied.status_code == 201
    assert denied.json()["outcome"] == "DENIED" and denied.json()["evidence_id"] is None
    async with sessions_fixture() as session:
        assert (await session.get(Evidence,observed.evidence_id)).validity == "VALID"
        rows=(await session.scalars(select(ProbeCall).where(ProbeCall.incident_id==inc)
                                    .order_by(ProbeCall.step_no))).all()
        assert len(rows)==2 and rows[1].outcome=="DENIED" and rows[1].evidence_id is None
        assert await session.scalar(select(func.count()).select_from(Evidence).where(Evidence.incident_id==inc))==1


@pytest.mark.asyncio
async def test_legacy_unknown_plan_preview_does_not_invent_postcondition(api_client, sessions_fixture):
    from uuid import uuid4
    from backend.models import IncidentPlan

    inc=await shared.create_incident(api_client,"legacy-plan")
    plan=uuid4()
    async with sessions_fixture.begin() as session:
        session.add(IncidentPlan(id=plan,tenant_id=shared.TENANT,incident_id=inc,target_id="checkout",
            action_id="LEGACY_DISABLED",plan_digest="a"*64,expected_version=1,evidence_ids=[],
            status="PROPOSED",version=1,review_epoch=1))
    view=await api_client.get(f"/v1/plans/{plan}",headers=HEADERS)
    assert view.status_code==200 and view.json()["action_id"]=="LEGACY_DISABLED"
    assert view.json()["postcondition"] is None
    assert (await api_client.get(f"/v1/plans/{plan}",headers=OTHER_HEADERS)).status_code==404
    async with sessions_fixture() as session:
        assert await session.scalar(select(func.count()).select_from(EffectReceipt))==0
