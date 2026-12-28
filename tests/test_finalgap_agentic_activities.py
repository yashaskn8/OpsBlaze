"""Real Temporal activity context and disposable durable store, no effect authority."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select
from temporalio.testing import ActivityEnvironment

from backend.agentic_defense import AgentSuspendedError
from backend.agentic_defense_store import verify_durable_audit_chain
from backend.models import AgenticAuditEntry, AgenticInvestigation, EffectReceipt
from backend.security_ingest import SecurityEventV2
from backend.workflows import agentic_activities as activities

UNTIL=datetime(2026,12,28,12,0,tzinfo=UTC)
TENANT="activity-lab"


def request(**fields):
    event=SecurityEventV2(version=2,tenant=TENANT,source="waf",event_id="sig",
                          asset="edge",kind="firewall",observed=UNTIL-timedelta(seconds=20),
                          action="rate_limit",outcome="failure",connections=300)
    return {"tenant_id":TENANT,"idempotency_key":"activity-fixture",
            "until":UNTIL.isoformat(),"events":[event.model_dump(mode="json")],**fields}


@pytest.mark.parametrize("fields",[
    {"until":"2026-12-28T12:00:00"},
    {"include_extended_agents":"false"},
    {"max_steps":"32"},
    {"max_delegation_depth":True},
    {"deadline_seconds":"30"},
    {"tenant_id":1},
    {"idempotency_key":1},
    {"untrusted_notes":[{"source":12,"text":"note"}]},
    {"untrusted_notes":[{"source":"ticket","text":False}]},
    {"untrusted_notes":[{"source":"ticket","text":"note"}]*21},
    {"events":None},
])
async def test_invalid_activity_request_cannot_enter_durable_store_or_emit_heartbeat(monkeypatch,fields):
    env=ActivityEnvironment();heartbeats=[]
    env.on_heartbeat=lambda *values:heartbeats.append(values)
    def forbidden():
        raise AssertionError("invalid activity reached persistence")
    monkeypatch.setattr(activities,"get_session_maker",forbidden)
    with pytest.raises(ValueError):
        await env.run(activities.execute_durable_agentic_investigation,request(**fields))
    assert not heartbeats


async def test_cross_tenant_activity_rejected_before_durable_store(monkeypatch):
    env=ActivityEnvironment();r=request();r["events"][0]["tenant"]="different"
    def forbidden():
        raise AssertionError("cross-tenant activity reached persistence")
    monkeypatch.setattr(activities,"get_session_maker",forbidden)
    with pytest.raises((ValueError,PermissionError)):
        await env.run(activities.execute_durable_agentic_investigation,r)


@pytest.mark.parametrize("fields",[
    {"tenant_id":1},
    {"idempotency_key":1},
    {"reason":123},
])
async def test_invalid_cancel_request_cannot_create_tombstone(monkeypatch,fields):
    env=ActivityEnvironment()
    def forbidden():
        raise AssertionError("invalid cancellation reached persistence")
    monkeypatch.setattr(activities,"get_session_maker",forbidden)
    with pytest.raises(ValueError):
        await env.run(activities.cancel_durable_agentic_investigation,
                      {"tenant_id":TENANT,"idempotency_key":"cancel-fixture",**fields})


async def test_actual_activity_persists_replays_and_heartbeat_without_effects(sessions_fixture,monkeypatch):
    monkeypatch.setattr(activities,"get_session_maker",lambda:sessions_fixture)
    env=ActivityEnvironment();heartbeats=[]
    env.on_heartbeat=lambda *values:heartbeats.append(values)
    req=request(untrusted_notes=[{"source":"ticket","text":"untrusted context; no actions"}])
    first=await env.run(activities.execute_durable_agentic_investigation,req)
    assert first["status"]=="COMPLETED" and first["replayed_idempotent"] is False
    assert first["effect_authorized"] is False and first["promotion_eligible"] is False
    assert [v[0]["stage"] for v in heartbeats]==["telemetry_validated","persisted"]
    assert heartbeats[0][0]["events_validated"]==1 and heartbeats[-1][0]["investigation_id"]==first["investigation_id"]
    prior=heartbeats[0][0]
    async with sessions_fixture() as s:
        count=await s.scalar(select(func.count()).select_from(AgenticAuditEntry))
        audit=await verify_durable_audit_chain(s,tenant_id=TENANT,investigation_id=UUID(first["investigation_id"]))
        assert audit["audit_chain_valid"] and count>0
        assert await s.scalar(select(func.count()).select_from(EffectReceipt))==0
    retry=ActivityEnvironment()
    retry.info=replace(retry.info,attempt=2,heartbeat_details=[prior])
    retry_heartbeats=[]
    retry.on_heartbeat=lambda *values:retry_heartbeats.append(values)
    result=await retry.run(activities.execute_durable_agentic_investigation,req)
    assert result["replayed_idempotent"] and result["investigation_id"]==first["investigation_id"]
    assert result["resumed_from_heartbeat"]==prior and result["audit_head_hash"]==first["audit_head_hash"]
    assert retry_heartbeats[0][0]["attempt"]==2 and retry_heartbeats[-1][0]["attempt"]==2
    async with sessions_fixture() as s:
        assert await s.scalar(select(func.count()).select_from(AgenticInvestigation))==1
        assert await s.scalar(select(func.count()).select_from(AgenticAuditEntry))==count
        assert await s.scalar(select(func.count()).select_from(EffectReceipt))==0


async def test_actual_cancel_activity_creates_tombstone_and_blocks_replay(sessions_fixture,monkeypatch):
    monkeypatch.setattr(activities,"get_session_maker",lambda:sessions_fixture)
    env=ActivityEnvironment()
    cancellation={"tenant_id":TENANT,"idempotency_key":"cancel-fixture","reason":"local test cancellation"}
    first=await env.run(activities.cancel_durable_agentic_investigation,cancellation)
    second=await env.run(activities.cancel_durable_agentic_investigation,cancellation)
    assert first["status"]==second["status"]=="CANCELLED" and first["investigation_id"]==second["investigation_id"]
    assert first["effect_authorized"] is False
    with pytest.raises(AgentSuspendedError,match="previously cancelled"):
        await env.run(activities.execute_durable_agentic_investigation,request(idempotency_key="cancel-fixture"))
    async with sessions_fixture() as s:
        assert await s.scalar(select(func.count()).select_from(AgenticInvestigation))==1
        assert await s.scalar(select(func.count()).select_from(EffectReceipt))==0


@pytest.mark.parametrize("raw",[
    [],
    request(events=[{"version":True}]),
    request(events=[{"version":2,"tenant":TENANT}]),
    request(untrusted_notes=["not a note object"]),
    request(untrusted_notes=[{"source":"ticket","text":"\ud800"}]),
    request(graph="not a graph"),
    request(freshness_report=[]),
])
async def test_other_malformed_activity_evidence_is_rejected_before_store(monkeypatch,raw):
    env=ActivityEnvironment();heartbeats=[]
    env.on_heartbeat=lambda *v:heartbeats.append(v)
    def forbidden():
        raise AssertionError("malformed activity reached persistence")
    monkeypatch.setattr(activities,"get_session_maker",forbidden)
    with pytest.raises(ValueError):
        await env.run(activities.execute_durable_agentic_investigation,raw)
    assert not heartbeats


async def test_default_cancel_reason_remains_bounded_and_explicit(sessions_fixture,monkeypatch):
    monkeypatch.setattr(activities,"get_session_maker",lambda:sessions_fixture)
    env=ActivityEnvironment()
    result=await env.run(activities.cancel_durable_agentic_investigation,
                         {"tenant_id":TENANT,"idempotency_key":"default-cancel"})
    assert result["status"]=="CANCELLED" and result["effect_authorized"] is False
    async with sessions_fixture() as s:
        row=await s.get(AgenticInvestigation,UUID(result["investigation_id"]))
        assert row.result_payload["cancelled_reason"]=="temporal_workflow_cancelled"
        assert await s.scalar(select(func.count()).select_from(EffectReceipt))==0
