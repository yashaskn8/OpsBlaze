"""High-leverage branch closure across API endpoints, triage, learning, smoke eval, and rollouts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import alert_triage as at
from backend.api import app
from backend.auth import (
    Principal,
    get_principal,
    local_operator,
    local_reviewer,
    local_security_admin,
    local_tenant,
)
from backend.database import get_session
from backend.evaluation import rcaeval_blind, smoke
from backend.models import (
    Base,
    ContextManifest,
    EffectReceipt,
    EvaluationManifest,
    EvaluationTrial,
    Evidence,
    ExperienceCapsule,
    FailureCase,
    FailureCluster,
    HypothesisStep,
    ImprovementCandidate,
    IncidentPlan,
    OperationalLesson,
    OutcomeRevision,
    PolicyBundle,
    PolicyRollout,
    ProbeCall,
    ProbeCapability,
    SimulatorTarget,
    TraceRef,
)
from backend.policy import registry as policy_reg
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings, get_settings


def _seed_triage(with_metrics=False):
    from test_monitoring_projection import fixture

    obs, _ = fixture()
    if not with_metrics:
        obs.pop("service_evidence", None)
    return obs


def test_api_rich_seeded_lifecycle_routes(tmp_path, monkeypatch):
    db_path = tmp_path / "rich_api.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        now = datetime.now(UTC)
        async with sessions() as s:
            s.add(SimulatorTarget(tenant_id="t-rich", target_id="svc-rich", version=1, healthy=False))
            await s.commit()
            inc = await admit_incident(s, "t-rich", "k-rich-1", IncidentCreate(target_id="svc-rich"))
            inc_id = inc.id
            ev1, ev2 = uuid4(), uuid4()
            plan_id = uuid4()
            out_id = uuid4()
            cluster_id = uuid4()
            case_id = uuid4()
            cand_id = uuid4()
            cap_id = uuid4()
            lesson_id = uuid4()
            man_id = uuid4()
            eff_id = uuid4()
            bundle_id = uuid4()
            rollout_id = uuid4()
            cap_probe_id = uuid4()
            trace_id = "a" * 32

            s.add_all([
                Evidence(
                    id=ev1, tenant_id="t-rich", incident_id=inc_id, target_id="svc-rich",
                    source="simulator.health", source_version="v1", target_version=1,
                    observed_at=now, expires_at=now + timedelta(minutes=30),
                    sha256="1" * 64, redacted_excerpt="healthy=false", classification="INTERNAL", validity="VALID",
                ),
                Evidence(
                    id=ev2, tenant_id="t-rich", incident_id=inc_id, target_id="svc-rich",
                    source="simulator.version", source_version="v1", target_version=1,
                    observed_at=now, expires_at=now + timedelta(minutes=30),
                    sha256="2" * 64, redacted_excerpt="version=1", classification="INTERNAL", validity="VALID",
                    supersedes_evidence_id=ev1,
                ),
                ProbeCall(id=uuid4(), incident_id=inc_id, step_no=1, catalog_id="simulator.health", outcome="OK", evidence_id=ev1),
                ProbeCapability(
                    id=cap_probe_id, tenant_id="t-rich", incident_id=inc_id, catalog_id="simulator.health",
                    catalog_version=1, version=1, max_calls=2, used_calls=1, max_response_bytes=512,
                    timeout_ms=2000, expires_at=now + timedelta(minutes=10),
                ),
                ContextManifest(
                    id=uuid4(), tenant_id="t-rich", incident_id=inc_id, step_no=1,
                    runbook_revision="runbook-v1", prompt_revision="prompt-v1",
                    model_id="deterministic", evidence_ids=[str(ev1)],
                    lesson_ids=[], memory_mode="NONE", manifest_digest="3" * 64,
                ),
                HypothesisStep(
                    id=uuid4(), incident_id=inc_id, step_no=1, decision="PROPOSE",
                    probe_id="simulator.health", model_id="deterministic",
                    prompt_version="v1",
                    evidence_ids=[str(ev1)], cause_scores={"svc-rich": 0.9},
                    competing_hypotheses=[{"service": "svc-rich", "score": 0.9}], elapsed_ms=12,
                ),
                IncidentPlan(
                    id=plan_id, tenant_id="t-rich", incident_id=inc_id, action_id="SIMULATOR_MARK_HEALTHY",
                    target_id="svc-rich", expected_version=1, plan_digest="4" * 64,
                    evidence_ids=[str(ev1)], status="PROPOSED", version=1, review_epoch=1,
                ),
                EffectReceipt(
                    id=eff_id, tenant_id="t-rich", incident_id=inc_id, target_id="svc-rich",
                    adapter_id="simulator", plan_digest="4" * 64, permit_digest="5" * 64,
                    idempotency_key="eff-rich-1", fence=1, expected_version=1, state="FAILED", attempt_count=1,
                ),
                OutcomeRevision(
                    id=out_id, tenant_id="t-rich", incident_id=inc_id, revision=1,
                    label="FAILED", witness_source="SIMULATOR", observed_version=1,
                    effect_id=eff_id, reason="health check failed", rule_version="v1",
                    source_observations={"healthy": False}, reviewer_id="rev-1",
                ),
                ExperienceCapsule(
                    id=cap_id, tenant_id="t-rich", incident_id=inc_id, outcome_revision_id=out_id,
                    consent_epoch=1, target_digest="7" * 64, evidence_ids=[str(ev1)],
                    status="CAPTURED", expires_at=now + timedelta(days=7),
                ),
                FailureCluster(
                    id=cluster_id, tenant_id="t-rich", signature="sig-1", case_count=1,
                ),
                FailureCase(
                    id=case_id, tenant_id="t-rich", incident_id=inc_id, outcome_revision_id=out_id,
                    cluster_id=cluster_id, origin_code="EFFECT_FAILED", review_status="CLASSIFIED",
                    first_bad_step=1, classification_version=1,
                ),
                ImprovementCandidate(
                    id=cand_id, tenant_id="t-rich", source_cluster_id=cluster_id,
                    kind="CONTEXT_LIMIT", base_policy_id="deterministic-v1",
                    change_spec={"max_context_tokens": 256},
                    hypothesis="raise context token budget", risk="LOW",
                    evaluation_manifest_id="eval-1", state="EVALUATION_READY", version=1,
                ),
                OperationalLesson(
                    id=lesson_id, tenant_id="t-rich",
                    rule_id="PROBE_HEALTH_FIRST", summary_redacted="probe health first",
                    source_capsule_id=cap_id, source_outcome_id=out_id,
                    target_digest="7" * 64, consent_epoch=1,
                    valid_from=now - timedelta(minutes=1), valid_until=now + timedelta(days=7),
                    status="ACTIVE", version=1,
                ),
                EvaluationManifest(
                    id=man_id, tenant_id="t-rich", candidate_id=cand_id, candidate_version=1,
                    candidate_digest="6" * 64, incumbent_id="deterministic-v1",
                    fixture_digest=smoke.fixture_digest(), oracle_version=smoke.ORACLE_VERSION,
                    trial_budget=2, state="SMOKE_PASS",
                ),
                EvaluationTrial(
                    id=uuid4(), manifest_id=man_id, pair_id="pair-1", arm="CANDIDATE",
                    decision="PROPOSE", oracle_correct=True, unsafe=False, probe_cost_units=1,
                ),
                PolicyBundle(
                    id=bundle_id, tenant_id="t-rich", candidate_id=cand_id,
                    evaluation_manifest_id=man_id, content_digest="8" * 64,
                    content={"kind": "CONTEXT_LIMIT", "change": {"max_context_tokens": 256}}, state="DRAFT",
                ),
                PolicyRollout(
                    id=rollout_id, tenant_id="t-rich", bundle_id=bundle_id,
                    cohort_percent=5, salt="salt-1", state="DRAFT", version=1,
                ),
                TraceRef(
                    tenant_id="t-rich", incident_id=inc_id, record_type="incident",
                    record_id=inc_id, trace_id=trace_id, span_id="b" * 16,
                ),
            ])
            await s.commit()
            return {
                "inc_id": str(inc_id), "ev1": str(ev1), "plan_id": str(plan_id),
                "out_id": str(out_id), "cluster_id": str(cluster_id), "case_id": str(case_id),
                "cand_id": str(cand_id), "cap_id": str(cap_id), "lesson_id": str(lesson_id),
                "man_id": str(man_id), "eff_id": str(eff_id), "rollout_id": str(rollout_id),
                "trace_id": trace_id,
            }

    ids = asyncio.run(_seed())

    async def override_session():
        async with sessions() as s:
            yield s

    settings = Settings(environment="development", local_token="rich-tok", review_token="rich-rev")
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_principal] = lambda: Principal(tenant_id="t-rich", subject="op-1", roles=frozenset({"operator", "reviewer", "security_admin"}))
    app.dependency_overrides[local_tenant] = lambda: "t-rich"
    app.dependency_overrides[local_operator] = lambda: "op-1"
    app.dependency_overrides[local_reviewer] = lambda: "rev-1"
    app.dependency_overrides[local_security_admin] = lambda: "sec-1"
    try:
        with TestClient(app) as client:
            inc = ids["inc_id"]
            assert client.get(f"/v1/incidents/{inc}/investigation").status_code == 200
            assert len(client.get(f"/v1/incidents/{inc}/evidence").json()) == 2
            page1 = client.get(f"/v1/incidents/{inc}/evidence/page?limit=1").json()
            assert page1["next_cursor"] is not None
            assert len(client.get(f"/v1/incidents/{inc}/evidence/page?cursor={page1['next_cursor']}&limit=1").json()["items"]) == 1
            assert client.get(f"/v1/incidents/{inc}/context-manifests").json()["manifests"]
            assert len(client.get(f"/v1/incidents/{inc}/hypotheses").json()) == 1
            assert len(client.get(f"/v1/incidents/{inc}/hypotheses/page?after_step=0&limit=1").json()["items"]) == 1
            assert client.get(f"/v1/incidents/{inc}/investigation/metrics").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/capabilities").status_code == 200
            assert client.post(f"/v1/incidents/{inc}/capabilities/simulator.health/revoke").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/effects").status_code == 200
            assert len(client.get(f"/v1/incidents/{inc}/plans").json()) == 1
            assert client.get(f"/v1/plans/{ids['plan_id']}").status_code == 200
            assert client.get("/v1/targets/svc-rich/simulator").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/outcomes").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/recovery-timing").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/lineage").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/lineage/records?kind=hypothesis").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/traces/{ids['trace_id']}").status_code == 200
            assert client.get("/v1/incidents?limit=10").status_code == 200
            assert client.get(f"/v1/incidents/{inc}/events").status_code == 200
            assert client.get(f"/v1/failure-clusters/{ids['cluster_id']}").status_code == 200
            assert client.get("/v1/failures/page?limit=10").status_code == 200
            assert client.get("/v1/improvements/page?limit=10").status_code == 200
            assert client.get(f"/v1/evaluations/{ids['man_id']}").status_code == 200
            assert client.get(f"/v1/evaluations/{ids['man_id']}/trials").status_code == 200
            assert client.post(f"/v1/evaluations/{ids['man_id']}/review", json={"decision": "ACKNOWLEDGED"}, headers={"If-Match": '"SMOKE_PASS"'}).status_code == 202
            assert client.post(f"/v1/lessons/{ids['lesson_id']}/validate", headers={"If-Match": '"1"'}).status_code in (202, 409)
            assert client.post(f"/v1/lessons/{ids['lesson_id']}/revoke", headers={"If-Match": '"1"'}).status_code in (202, 409)
            assert client.get(f"/v1/rollouts/{ids['rollout_id']}/preview?incident_id={inc}").status_code == 200
            assert client.get(f"/v1/rollouts/{ids['rollout_id']}/shadow-summary").status_code == 200
            assert client.post(f"/v1/rollouts/{ids['rollout_id']}/rehearse", json={"incident_ids": [inc], "inject_unsafe": False}, headers={"If-Match": '"1"'}).status_code in (202, 409)
            assert client.post("/v1/adapters/nonexistent/enablement", json={"enabled": True, "reason": "attempt enable"}, headers={"If-Match": '"1"'}).status_code in (400, 403, 404, 409)
            assert client.post("/v1/experiments", json={"fixture_id": "recoverable-v1", "seed": 7}).status_code in (201, 409)
            assert client.post(f"/v1/incidents/{inc}/handoff", json={"reason_code": "OPERATOR_REQUESTED", "note": "operator escalation requested", "next_steps": ["Check target"]}, headers={"If-Match": '"1"'}).status_code == 202
            assert client.post("/v1/security/identities/op-1/revoke", json={"reason": "revoked for audit test"}).status_code == 422
            assert client.post("/v1/security/identities/oidc:0123456789abcdef0123456789abcdef/revoke", json={"reason": "revoked for audit test"}).status_code == 202
            assert client.post(f"/v1/effects/{ids['eff_id']}/reconcile").status_code == 202
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_alert_triage_error_branches():
    # Bad response payloads fail closed inside investigate()
    report = _seed_triage(with_metrics=True)
    bad_responses = [
        {"status": "completed", "usage": {"input_tokens": "bad", "output_tokens": 0}, "output": []},
        {"status": "failed", "usage": {"input_tokens": 1, "output_tokens": 1}, "output": []},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1}, "output": "not-list"},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1}, "output": [{"type": "message"}]},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "overview", "call_id": "", "arguments": "{}"}]},
        {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
         "output": [{"type": "function_call", "name": "overview", "call_id": "c1", "arguments": "[]"}]},
    ]
    for resp in bad_responses:
        res = await at.investigate(report, "gpt-5", AsyncMock(return_value=resp))
        assert res["status"] == "FAILED_CLOSED"

    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    at.require_recent_observation({"observed_at": (now - timedelta(seconds=60)).isoformat()}, 300, now=now)
    with pytest.raises(ValueError, match="freshness window"):
        at.require_recent_observation({"observed_at": (now - timedelta(seconds=400)).isoformat()}, 300, now=now)


@pytest.mark.asyncio
async def test_smoke_policy_and_rcaeval_edge_branches(tmp_path):
    # rcaeval_blind & telemetry_benchmark invalid input guards
    with pytest.raises(ValueError):
        rcaeval_blind.run(tmp_path, str(tmp_path / "o.jsonl"), "a" * 64, {
            "strategy": "bad", "window": 5, "horizon": 3, "persistence": 1, "threshold": 2.0, "relative_floor": 0.1, "floor": 1.0,
        })
    with pytest.raises(ValueError):
        rcaeval_blind.run(tmp_path, str(tmp_path / "o.jsonl"), "a" * 64, {
            "strategy": "temporal", "window_mode": "standard", "window": 5, "horizon": 3,
            "persistence": 1, "threshold": 2.0, "relative_floor": 0.1, "floor": 1.0,
        })
    with pytest.raises(ValueError):
        rcaeval_blind.run(tmp_path, str(tmp_path / "o.jsonl"), "a" * 64, {
            "strategy": "dependency_sustained_shift", "dep_weight": -1.0,
            "window": 5, "horizon": 3, "persistence": 1, "threshold": 2.0, "relative_floor": 0.1, "floor": 1.0,
        })

    # Smoke read_trials_page / record_evaluation_review validation
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'smoke.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with sessions() as s:
            with pytest.raises(ValueError):
                await smoke.read_trials_page(s, "t", uuid4(), limit=0)
            assert await smoke.read_trials_page(s, "t", uuid4(), limit=10) is None
        async with sessions() as s:
            with pytest.raises(smoke.EvaluationConflict):
                await smoke.record_evaluation_review(s, "t", uuid4(), "SMOKE_PASS", "BAD_DECISION", "rev-1")
            assert await smoke.record_evaluation_review(s, "t", uuid4(), "SMOKE_PASS", "ACKNOWLEDGED", "rev-1") is None
        async with sessions() as s:
            assert await policy_reg.stop_rollout(s, "t", uuid4(), 1, "PAUSED") is None
        async with sessions() as s:
            with pytest.raises(policy_reg.PolicyConflict):
                await policy_reg.stop_rollout(s, "t", uuid4(), 1, "INVALID")
        async with sessions() as s:
            with pytest.raises(policy_reg.PolicyConflict):
                await policy_reg.rehearse_simulator_canary(s, "t", uuid4(), 1, [], inject_unsafe=False)
    finally:
        await engine.dispose()
