"""Targeted branch-coverage tests for critical admission, approval, revocation, outbox, and dispatch paths."""

import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from temporalio.client import WorkflowExecutionStatus
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from backend.models import (
    ApprovalGrant,
    IdentityProviderEvent,
    Incident,
    IncidentPlan,
)
from backend.plans import (
    PlanConflict,
    decide_plan,
    execute_approved_simulator_plan,
    revoke_approval,
)
from backend.schemas import IncidentCreate
from backend.security.revocation import revoke_identity
from backend.services import (
    VersionConflict,
    acknowledge_review,
    admit_incident,
    enforce_active_capacity,
    request_cancellation,
    reserve_admission_slot,
)
from backend.settings import Settings
from backend.workers import dispatcher, lineage_rebuild
from backend.workers.outbox import acknowledge_claim, claim_intent, claim_intent_batch


@pytest.mark.asyncio
async def test_revocation_validation_replay_and_grant_cascade(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="self-revoke"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "alice", "compromised key")

    with pytest.raises(ValueError, match="8–256 characters"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "sec-admin", "short")

    with pytest.raises(ValueError, match="invalid signed event digest"):
        async with sessions() as s:
            await revoke_identity(s, "t1", "alice", "sec-admin", "valid reason text", event_digest="bad")

    digest_a = "a" * 64
    digest_b = "b" * 64
    plan_id = uuid4()
    grant_id = uuid4()
    inc_id = uuid4()
    now = datetime.now(UTC)
    async with sessions() as s:
        async with s.begin():
            s.add(Incident(id=inc_id, tenant_id="t1", client_key="k1", request_sha256="f" * 64, target_id="checkout"))
            s.add(IncidentPlan(
                id=plan_id, tenant_id="t1", incident_id=inc_id, target_id="checkout",
                expected_version=1, action_id="SIMULATOR_MARK_HEALTHY", status="APPROVED",
                version=2, plan_digest="d" * 64, evidence_ids=["e1", "e2"],
            ))
            s.add(ApprovalGrant(
                id=grant_id, tenant_id="t1", plan_id=plan_id,
                plan_digest="d" * 64, reviewer_id="alice",
                scope="SIMULATOR_MARK_HEALTHY", decision="APPROVE",
                state="APPROVED", reason="valid revocation check",
                version=1, expires_at=now + timedelta(minutes=10),
            ))

    async with sessions() as s:
        revoked, count = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
        )
    assert count == 1
    assert revoked.actor_id == "alice"

    async with sessions() as s:
        grant = await s.get(ApprovalGrant, grant_id)
        plan = await s.get(IncidentPlan, plan_id)
        assert grant.state == "REVOKED"
        assert plan.status == "REVOKED"

    # Replaying same digest returns 0 without duplicating revocations
    async with sessions() as s:
        revoked2, count2 = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
        )
    assert count2 == 0 and revoked2.actor_id == "alice"

    # Second distinct digest on already-revoked actor records event idempotently
    async with sessions() as s:
        revoked3, count3 = await revoke_identity(
            s, "t1", "alice", "sec-admin", "compromised reviewer credential", event_digest=digest_b,
        )
    assert count3 == 0 and revoked3.actor_id == "alice"

    # Replaying digest for a different tenant/actor fails closed
    with pytest.raises(ValueError, match="identity mismatch"):
        async with sessions() as s:
            await revoke_identity(
                s, "t1", "bob", "sec-admin", "compromised reviewer credential", event_digest=digest_a,
            )

    # Orphan event ledger entry without RevokedIdentity fails closed
    orphan_digest = "c" * 64
    async with sessions() as s:
        async with s.begin():
            s.add(IdentityProviderEvent(event_digest=orphan_digest, tenant_id="t1", actor_id="ghost"))
    with pytest.raises(ValueError, match="no revocation"):
        async with sessions() as s:
            await revoke_identity(
                s, "t1", "ghost", "sec-admin", "compromised reviewer credential", event_digest=orphan_digest,
            )


@pytest.mark.asyncio
async def test_services_edge_limits_and_state_conflicts(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="positive"):
        async with sessions() as s:
            await reserve_admission_slot(s, "t1", limit=0)

    bad_settings = Settings(_env_file=None, max_active_incidents_per_tenant=0, max_active_incidents_global=10)
    with pytest.raises(ValueError, match="positive"):
        async with sessions() as s:
            await enforce_active_capacity(s, "t1", settings=bad_settings)

    # Missing incident returns None on cancel / ack review
    async with sessions() as s:
        assert await request_cancellation(s, "t1", uuid4(), 1) is None
    async with sessions() as s:
        assert await acknowledge_review(s, "t1", uuid4(), 1) is None

    async with sessions() as s:
        inc = await admit_incident(s, "t1", "ck1", IncidentCreate(target_id="checkout"))

    with pytest.raises(VersionConflict, match="version changed"):
        async with sessions() as s:
            await request_cancellation(s, "t1", inc.id, 99)

    with pytest.raises(VersionConflict, match="not awaiting review"):
        async with sessions() as s:
            await acknowledge_review(s, "t1", inc.id, inc.status_version)

    # Cancel once -> CANCEL_REQUESTED, second attempt is past cancellable checkpoint
    async with sessions() as s:
        cancelled = await request_cancellation(s, "t1", inc.id, 1)
    assert cancelled.status_projection == "CANCEL_REQUESTED"
    with pytest.raises(VersionConflict, match="cancellable checkpoint"):
        async with sessions() as s:
            await request_cancellation(s, "t1", inc.id, 2)


@pytest.mark.asyncio
async def test_outbox_validation_and_claim_edges(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(ValueError, match="domain"):
        await claim_intent_batch(sessions, domain="other")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="between 1 and 20"):
        await claim_intent_batch(sessions, limit=0)
    with pytest.raises(ValueError, match="between 1 and 20"):
        await claim_intent_batch(sessions, limit=21)
    assert await claim_intent(sessions) is None

    async with sessions() as s:
        inc = await admit_incident(s, "t1", "ob1", IncidentCreate(target_id="checkout"))
    claim = await claim_intent(sessions, tenant_filter="t1")
    assert claim is not None and claim[2] == str(inc.id)
    # Wrong attempt cannot acknowledge; right attempt succeeds once
    stale = (*claim[:5], 999)
    assert not await acknowledge_claim(sessions, stale)
    assert await acknowledge_claim(sessions, claim)
    assert not await acknowledge_claim(sessions, claim)


@pytest.mark.asyncio
async def test_dispatcher_variants_and_error_branches(sessions_fixture, monkeypatch):
    sessions = sessions_fixture
    client = AsyncMock()
    iid = str(uuid4())
    pid = str(uuid4())

    # WorkflowAlreadyStartedError is swallowed cleanly
    client.start_workflow.side_effect = WorkflowAlreadyStartedError("wid", "IncidentWorkflow")
    await dispatcher.deliver_intent(client, (1, "t1", iid, "START_WORKFLOW", None))
    await dispatcher.deliver_intent(client, (2, "t1", iid, "MANUAL_INVESTIGATE", None))

    # Signals
    handle = AsyncMock()
    client.get_workflow_handle = lambda *_args, **_kw: handle
    await dispatcher.deliver_intent(client, (3, "t1", iid, "CANCEL_WORKFLOW", None))
    await dispatcher.deliver_intent(client, (4, "t1", iid, "ACKNOWLEDGE_REVIEW", None))
    await dispatcher.deliver_intent(client, (5, "t1", iid, "PLAN_DECIDED", {"plan_id": pid, "approved": True}))
    assert handle.signal.await_count == 3

    # OPERATOR_HANDOFF NOT_FOUND fallback to COMPLETED + NEEDS_REVIEW succeeds
    handle.signal.side_effect = RPCError("not found", RPCStatusCode.NOT_FOUND, b"")
    handle.describe.return_value = type("Desc", (), {
        "id": dispatcher.workflow_id("t1", uuid4()) if False else f"opsblaze/t1/{iid}",
        "workflow_type": "IncidentWorkflow",
        "status": WorkflowExecutionStatus.COMPLETED,
        "run_id": "run-1",
    })()
    handle.result.return_value = "NEEDS_REVIEW"
    await dispatcher.deliver_intent(client, (6, "t1", iid, "OPERATOR_HANDOFF", None))

    # Non-NOT_FOUND RPCError re-raises
    handle.signal.side_effect = RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")
    with pytest.raises(RPCError):
        await dispatcher.deliver_intent(client, (7, "t1", iid, "OPERATOR_HANDOFF", None))

    # Invalid payloads & unsupported kinds
    for intent in (
        (8, "t1", iid, "PLAN_DECIDED", None),
        (9, "t1", iid, "PLAN_DECIDED", {"plan_id": "not-a-uuid", "approved": True}),
        (10, "t1", iid, "PLAN_DECIDED", {"plan_id": pid.upper(), "approved": True}),
        (11, "t1", iid, "UNKNOWN_KIND", None),
    ):
        with pytest.raises(ValueError):
            await dispatcher.deliver_intent(client, intent)

    # Empty claim, claim failure, and item timeout handling
    assert not await dispatcher.dispatch_once(client, sessions)
    monkeypatch.setattr(dispatcher, "claim_intent", AsyncMock(side_effect=RuntimeError("db down")))
    assert not await dispatcher.dispatch_once(client, sessions)
    monkeypatch.setattr(dispatcher, "claim_intent_batch", AsyncMock(side_effect=RuntimeError("db down")))
    assert await dispatcher.dispatch_batch(client, sessions) == 0
    monkeypatch.setattr(dispatcher, "_deliver_and_ack_inner", AsyncMock(side_effect=TimeoutError()))
    await dispatcher._deliver_and_ack(client, sessions, (12, "t1", iid, "START_WORKFLOW", None, 1))


@pytest.mark.asyncio
async def test_plans_validation_and_revocation_edges(sessions_fixture):
    sessions = sessions_fixture
    with pytest.raises(PlanConflict, match="unsupported decision"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "MAYBE")
    with pytest.raises(PlanConflict, match="epoch"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "APPROVE", review_epoch=0)
    with pytest.raises(PlanConflict, match="8–256"):
        async with sessions() as s:
            await decide_plan(s, "t1", uuid4(), 1, "APPROVE", reason="no")
    with pytest.raises(PlanConflict, match="8–256"):
        async with sessions() as s:
            await revoke_approval(s, "t1", uuid4(), 1, "revoker", "short")
    async with sessions() as s:
        assert await revoke_approval(s, "t1", uuid4(), 1, "revoker", "valid revocation reason") is None

    # Execute guard checks on missing or invalid plan
    assert await execute_approved_simulator_plan(sessions, "t1", uuid4(), uuid4()) == "NEEDS_REVIEW"

    # Expired grant & wrong review epoch fail closed cleanly
    pid = uuid4()
    gid = uuid4()
    iid = uuid4()
    async with sessions() as s:
        async with s.begin():
            s.add(Incident(id=iid, tenant_id="t1", client_key="p1", request_sha256="e" * 64, target_id="checkout"))
            s.add(IncidentPlan(
                id=pid, tenant_id="t1", incident_id=iid, target_id="checkout",
                expected_version=1, action_id="SIMULATOR_MARK_HEALTHY", status="APPROVED",
                version=2, plan_digest="d" * 64, evidence_ids=["a", "b"], review_epoch=1,
            ))
            s.add(ApprovalGrant(
                id=gid, tenant_id="t1", plan_id=pid,
                plan_digest="d" * 64, reviewer_id="rev",
                scope="SIMULATOR_MARK_HEALTHY", decision="APPROVE",
                state="APPROVED", reason="expired grant check", version=1,
                expires_at=datetime.now(UTC) - timedelta(seconds=5),
            ))
    assert await execute_approved_simulator_plan(sessions, "t1", iid, pid) == "NEEDS_REVIEW"

    with pytest.raises(PlanConflict, match="version changed"):
        async with sessions() as s:
            await revoke_approval(s, "t1", gid, 99, "revoker", "valid revocation reason")

    async with sessions() as s:
        async with s.begin():
            plan = await s.get(IncidentPlan, pid)
            plan.status = "REJECTED"
    with pytest.raises(PlanConflict, match="longer available"):
        async with sessions() as s:
            await revoke_approval(s, "t1", gid, 1, "revoker", "valid revocation reason")


@pytest.mark.asyncio
async def test_lineage_rebuild_cli_paths(sessions_fixture, monkeypatch, capsys):
    sessions = sessions_fixture
    async with sessions() as s:
        inc = await admit_incident(s, "t1", "lr1", IncidentCreate(target_id="checkout"))
    monkeypatch.setattr(lineage_rebuild, "get_session_maker", lambda: sessions)

    # Orphan cleanup with cursor fails arg validation
    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "orphans", "--cursor", str(uuid4())])
    with pytest.raises(SystemExit) as exc:
        await lineage_rebuild.main()
    assert exc.value.code == 2

    # Valid orphan cleanup + valid page rebuild + missing incident exit 1
    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "orphans"])
    await lineage_rebuild.main()
    assert '"more": false' in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(inc.id), "--kind", "hypothesis"])
    await lineage_rebuild.main()
    assert '"processed": 0' in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["lr", "--tenant", "t1", "--incident", str(uuid4()), "--kind", "hypothesis"])
    with pytest.raises(SystemExit) as exc2:
        await lineage_rebuild.main()
    assert exc2.value.code == 1


def test_dashboard_projection_and_monitoring_history_branches():
    import httpx

    from backend.dashboard_projection import (
        DashboardService,
        bounded_measurement,
        dashboard_query_count,
        project_dashboard,
    )
    from backend.monitoring_history import STEP, WINDOW, fetch_history, history_result

    # dashboard_query_count validation & counting
    assert dashboard_query_count({"services": {"api": {}}}) == 0
    assert dashboard_query_count({
        "services": {"api": {}},
        "dashboard": {"api": {"region": "US-East", "queries": {"p50_ms": "q1", "p95_ms": "q2", "p99_ms": "q3"}}},
    }) == 3
    for bad in (
        {"services": {"api": {}}, "dashboard": {}},
        {"services": {"api": {}}, "dashboard": {"missing": {"region": "US-East", "queries": {"error_ratio_1h": "q"}}}},
        {"services": {"api": {}}, "dashboard": {"api": {"region": "Mars", "queries": {"error_ratio_1h": "q"}}}},
        {"services": {"api": {}}, "dashboard": {"api": {"region": "US-East", "queries": {"bad": "q"}}}},
        {"services": {"api": {}}, "dashboard": {"api": {"region": "US-East", "queries": {"p50_ms": "q1"}}}},
        {"services": {"api": {}}, "dashboard": {"api": {"region": "US-East", "queries": {"error_ratio_1h": "   "}}}},
    ):
        with pytest.raises(ValueError):
            dashboard_query_count(bad)

    assert bounded_measurement("p50_ms", None) is None
    assert bounded_measurement("error_ratio_1h", 2.0) is None
    assert bounded_measurement("p50_ms", 10.5) == 10.5

    with pytest.raises(ValueError, match="percentiles"):
        DashboardService(
            slot=1, region="US-East", state="WITHIN_CONFIGURED_THRESHOLDS", firing=0, pending=0,
            p50_ms=20.0, p95_ms=10.0, p99_ms=30.0, error_ratio_1h=0.0, availability_7d=1.0,
            slo_objective=None, slo_state=None, slo_burn_1h=None, slo_burn_6h=None,
        )
    with pytest.raises(ValueError, match="incomplete SLO"):
        DashboardService(
            slot=1, region="US-East", state="WITHIN_CONFIGURED_THRESHOLDS", firing=0, pending=0,
            p50_ms=1.0, p95_ms=2.0, p99_ms=3.0, error_ratio_1h=0.0, availability_7d=1.0,
            slo_objective=0.99, slo_state=None, slo_burn_1h=None, slo_burn_6h=None,
        )
    with pytest.raises(ValueError, match="burn rate"):
        DashboardService(
            slot=1, region="US-East", state="WITHIN_CONFIGURED_THRESHOLDS", firing=0, pending=0,
            p50_ms=None, p95_ms=None, p99_ms=None, error_ratio_1h=0.0, availability_7d=1.0,
            slo_objective=None, slo_state=None, slo_burn_1h=1.0, slo_burn_6h=None,
        )

    assert project_dashboard({"services": {}}) is None
    projected = project_dashboard({
        "dashboard": {"svc-a": {"region": "EU-Central", "measurements": {"p50_ms": 30, "p95_ms": 10, "p99_ms": 20, "error_ratio_1h": 0.01}}},
        "services": {
            "svc-a": {"firing": 1, "pending": 0, "signals": {"slo_burn": {"state": "BREACHED", "objective": 0.99, "windows": {"1h": {"burn_rate": 2.0}, "6h": {"burn_rate": 1.2}}}}},
            "svc-b": {"firing": 0, "pending": 0, "signals": {"latency": {"state": "NO_DATA"}}},
        },
    })
    assert projected[0].state == "ATTENTION" and projected[0].p50_ms is None
    assert projected[1].state == "UNKNOWN"

    # monitoring_history validation + result
    end = WINDOW * STEP
    values = [[end - (WINDOW - i) * STEP, "1.0"] for i in range(WINDOW + 1)]
    assert history_result({"status": "success", "data": {"resultType": "matrix", "result": []}}, end)["state"] == "NO_DATA"
    res = history_result({"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values}]}}, end)
    assert res["state"] == "NO_ANOMALY_DETECTED" and res["samples"] == WINDOW + 1
    with pytest.raises(ValueError):
        history_result({"status": "error"}, end)
    with pytest.raises(ValueError):
        history_result({"status": "success", "data": {"resultType": "vector", "result": []}}, end)
    with pytest.raises(ValueError):
        history_result({"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values[:-1]}]}}, end)

    import asyncio
    import json as _json

    class _ChunkStream(httpx.AsyncByteStream):
        def __init__(self, payload_bytes: bytes):
            self._data = payload_bytes

        async def __aiter__(self):
            yield self._data

    async def run_fetch():
        ok_bytes = _json.dumps({"status": "success", "data": {"resultType": "matrix", "result": []}}).encode()
        transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=_ChunkStream(ok_bytes)))
        async with httpx.AsyncClient(transport=transport) as cl:
            out = await fetch_history(cl, "http://prom.local/api/v1/query_range", "up", end)
            assert out["state"] == "NO_DATA"
        bad_enc = httpx.MockTransport(lambda req: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=_ChunkStream(b"{}")))
        async with httpx.AsyncClient(transport=bad_enc) as cl:
            with pytest.raises(ValueError, match="unexpected encoding"):
                await fetch_history(cl, "http://prom.local/api/v1/query_range", "up", end)

    asyncio.run(run_fetch())


@pytest.mark.asyncio
async def test_evolution_and_monitoring_worker_branches(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.exceptions import ApplicationError

    from backend.monitoring_binding import config_pin
    from backend.workers import evolution as evo_worker
    from backend.workers import monitoring as mon_worker

    # Evolution worker guardrails & schedule
    bad_settings = Settings(_env_file=None, environment="production", temporal_namespace="default", ai_advisory_enabled=False)
    with pytest.raises(ValueError, match="development"):
        evo_worker.require_lab(bad_settings)
    lab_settings = Settings(_env_file=None, environment="development", temporal_namespace="opsblaze-evolution-lab", ai_advisory_enabled=False)
    evo_worker.require_lab(lab_settings)
    sched = evo_worker.daily_schedule()
    assert sched.state.paused is True

    monkeypatch.setattr(evo_worker, "get_settings", lambda: lab_settings)
    journal_path = tmp_path / "evo-journal.json"
    monkeypatch.setenv("OPSBLAZE_EVOLUTION_JOURNAL", str(journal_path))
    run_uuid = str(uuid4())
    monkeypatch.setattr(evo_worker.activity, "info", lambda: SimpleNamespace(workflow_run_id=run_uuid))
    report = await evo_worker.run_disposable_evolution()
    assert report["scope"] == "SIMULATOR_LAB_ONLY"
    await evo_worker.run("history")
    await evo_worker.run("load", run_id=run_uuid)
    monkeypatch.setattr(evo_worker, "connect_temporal", AsyncMock(return_value=AsyncMock()))
    await evo_worker.run("submit")
    await evo_worker.run("schedule")
    with pytest.raises(ValueError, match="evolution workflow ID"):
        await evo_worker.run("result", workflow_id="bad-id")
    monkeypatch.setattr(evo_worker, "publish_review", AsyncMock(side_effect=RuntimeError("boom")))
    with pytest.raises(ApplicationError):
        await evo_worker.run_disposable_evolution()

    # Monitoring worker validation & activity paths
    assert mon_worker.queue_for("prom-main") == "opsblaze-monitoring-v1-prom-main"
    cfg = {
        "source_id": "prom-main",
        "kind": "prometheus",
        "base_url": "https://prom.example.com",
        "services": {"checkout": {"latency": {"query": "up"}}},
    }
    pin = config_pin(cfg)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    acts = mon_worker.MonitoringActivities(cfg, "t1", engine)
    monkeypatch.setattr(mon_worker.activity, "info", lambda: SimpleNamespace(workflow_id="monitoring-wrong"))
    valid_req = {"run_id": str(uuid4()), "tenant": "t1", "source": "prom-main", "config_sha256": pin}
    with pytest.raises(ApplicationError) as exc_app:
        await acts.collect_monitoring_review(valid_req)
    assert exc_app.value.non_retryable is True
    with pytest.raises(ApplicationError):
        await acts.collect_monitoring_review({**valid_req, "tenant": "other"})

    # Happy path collect_monitoring_review mocking boundary callbacks cleanly
    from backend.monitoring_projection import snapshot_digest
    monkeypatch.setattr(mon_worker.activity, "info", lambda: SimpleNamespace(workflow_id="monitoring-" + valid_req["run_id"]))
    monkeypatch.setattr(mon_worker, "check_source", AsyncMock())
    monkeypatch.setattr(mon_worker, "lookup_run", AsyncMock(return_value=None))
    now_iso = datetime.now(UTC).isoformat()
    obs = {
        "schema_version": 1, "source": "prometheus_active_alerts", "observed_at": now_iso,
        "alerts": [],
        "service_evidence": {
            "version": 1,
            "config_sha256": pin,
            "services": {"checkout": {"firing": 0, "pending": 0, "signals": {"latency": {"state": "WITHIN_THRESHOLD", "complete": True, "available": True}}}},
        },
    }
    expected_digest = snapshot_digest(obs)
    monkeypatch.setattr(mon_worker, "publish_run", AsyncMock(return_value=expected_digest))
    monkeypatch.setattr(mon_worker, "collect_evidence", AsyncMock(return_value=obs))
    monkeypatch.setattr(mon_worker, "aggregate", lambda o: {"firing": {"total": 0}, "pending": {"total": 0}})
    monkeypatch.setattr(mon_worker, "metric_context", lambda o: [])
    res = await acts.collect_monitoring_review(valid_req)
    assert res["scope"] == "READ_ONLY_MONITORING_RUN" and res["snapshot_sha256"] == expected_digest
    await engine.dispose()


@pytest.mark.asyncio
async def test_policy_registry_rollout_canary_and_effect_state_machine(sessions_fixture):
    from backend.adapters.simulator import Permit
    from backend.effects.gateway import EffectConflict, prepare_receipt, set_state
    from backend.evaluation.fixtures import ORACLE_VERSION, fixture_digest
    from backend.evaluation.smoke import sha
    from backend.models import EvaluationManifest, FailureCluster, ImprovementCandidate
    from backend.policy.constants import INCUMBENT_POLICY_ID
    from backend.policy.registry import (
        PolicyConflict,
        create_rollout,
        record_shadow_observation,
        register_bundle,
        rehearse_simulator_canary,
        shadow_summary,
        stop_rollout,
    )

    sessions = sessions_fixture
    cluster_id = uuid4()
    cand_id = uuid4()
    eval_id = uuid4()
    change = {"max_context_tokens": 512}
    cand_digest = sha({"kind": "CONTEXT_LIMIT", "change": change})
    async with sessions() as s:
        async with s.begin():
            s.add(FailureCluster(
                id=cluster_id, tenant_id="t1", signature="sig-1",
                version=1, case_count=1, quarantined=False,
            ))
            await s.flush()
            s.add(ImprovementCandidate(
                id=cand_id, tenant_id="t1", source_cluster_id=cluster_id,
                base_policy_id=INCUMBENT_POLICY_ID, kind="CONTEXT_LIMIT",
                change_spec=change, hypothesis="bounded context", risk="LOW",
                evaluation_manifest_id="fixed-smoke-v1", version=1,
                state="EVALUATION_READY", created_by="local_operator",
            ))
            await s.flush()
            s.add(EvaluationManifest(
                id=eval_id, tenant_id="t1", candidate_id=cand_id, candidate_version=1,
                candidate_digest=cand_digest, incumbent_id=INCUMBENT_POLICY_ID,
                fixture_digest=fixture_digest(), oracle_version=ORACLE_VERSION,
                trial_budget=12, state="SMOKE_PASS",
            ))
    async with sessions() as s:
        bundle = await register_bundle(s, "t1", cand_id, eval_id)
        bundle_again = await register_bundle(s, "t1", cand_id, eval_id)
        assert bundle.id == bundle_again.id
    with pytest.raises(PolicyConflict, match="1–5 percent"):
        async with sessions() as s:
            await create_rollout(s, "t1", bundle.id, 10)
    async with sessions() as s:
        rollout = await create_rollout(s, "t1", bundle.id, 5)

    async with sessions() as s:
        inc = await admit_incident(s, "t1", "pol-inc-1", IncidentCreate(target_id="checkout"))
    inc_id = inc.id
    async with sessions() as s:
        sh1 = await record_shadow_observation(s, "t1", rollout.id, inc_id)
        sh2 = await record_shadow_observation(s, "t1", rollout.id, inc_id)
        assert sh1.id == sh2.id
        summ = await shadow_summary(s, "t1", rollout.id)
        assert summ["shadow_count"] == 1 and summ["promotion_eligible"] is False

    # Rehearse unsafe canary triggers automatic ROLLED_BACK state
    with pytest.raises(PolicyConflict, match="1–25"):
        async with sessions() as s:
            await rehearse_simulator_canary(s, "t1", rollout.id, 1, [])
    async with sessions() as s:
        canary = await rehearse_simulator_canary(s, "t1", rollout.id, 1, [inc_id], inject_unsafe=True)
        assert canary["aborted"] is True and canary["state"] == "ROLLED_BACK"
    with pytest.raises(PolicyConflict, match="current state"):
        async with sessions() as s:
            await stop_rollout(s, "t1", rollout.id, canary["version"], "PAUSED")

    # Effect state machine transitions & conflicts
    permit = Permit(
        tenant_id="t1", target_id="checkout", incident_id=inc_id,
        action_digest="a" * 64, fence=1, expected_version=1,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    eff_id = await prepare_receipt(sessions, permit)
    await set_state(sessions, eff_id, "SENT")
    with pytest.raises(EffectConflict, match="already dispatched"):
        await set_state(sessions, eff_id, "SENT")
    with pytest.raises(EffectConflict, match="invalid receipt transition"):
        await set_state(sessions, eff_id, "PREPARED")
    with pytest.raises(ValueError, match="unknown receipt"):
        await set_state(sessions, uuid4(), "SENT")


@pytest.mark.asyncio
async def test_api_http_edge_routes_and_errors(sessions_fixture, monkeypatch):
    import httpx

    from backend.api import app
    from backend.database import get_session
    from backend.settings import get_settings

    settings = Settings(
        _env_file=None,
        environment="development",
        local_token="cov-local-tok",
        review_token="cov-review-tok",
    )

    async def _override_session():
        async with sessions_fixture() as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        transport = httpx.ASGITransport(app=app)
        headers = {"X-Tenant-Id": "t1", "X-OpsBlaze-Token": "cov-local-tok"}
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/healthz")).status_code == 200
            rp = await client.get("/release-profile")
            assert rp.status_code == 200 and rp.headers["cache-control"] == "no-store"
            assert (await client.get("/v1/health/ready")).status_code == 200

            bad_blank = await client.post("/v1/incidents", json={"target_id": "checkout"}, headers={**headers, "Idempotency-Key": "   "})
            assert bad_blank.status_code == 422

            r = await client.post("/v1/incidents", json={"target_id": "checkout"}, headers={**headers, "Idempotency-Key": "cov-k1"})
            assert r.status_code == 202
            iid = r.json()["id"]

            r_dup = await client.post("/v1/incidents", json={"target_id": "other"}, headers={**headers, "Idempotency-Key": "cov-k1"})
            assert r_dup.status_code == 409

            missing = await client.get(f"/v1/incidents/{uuid4()}", headers=headers)
            assert missing.status_code == 404

            got = await client.get(f"/v1/incidents/{iid}", headers=headers)
            assert got.status_code == 200 and got.headers["etag"] == '"1"'

            bad_match = await client.post(f"/v1/incidents/{iid}/cancel", headers={**headers, "If-Match": "abc"})
            assert bad_match.status_code == 400

            bad_ack = await client.post(f"/v1/incidents/{iid}/acknowledge", headers={**headers, "If-Match": '"1"'})
            assert bad_ack.status_code == 409

            listed = await client.get("/v1/incidents", headers=headers)
            assert listed.status_code == 200 and len(listed.json()) == 1
            for path in (
                "/v1/auth/me",
                "/v1/tools/catalog",
                "/v1/operations/queues",
                "/v1/operations/dead-letters",
                "/v1/operations/audit",
                "/v1/operations/report",
                "/v1/operations/runbooks",
                "/v1/operations/attention",
                "/v1/operations/sources",
                "/v1/operations/learning-health",
                "/v1/operations/model-budget",
                "/v1/operations/incidents",
                f"/v1/operations/incidents/{iid}",
                "/v1/experiences",
                "/v1/failure-clusters",
                "/v1/improvements",
                "/v1/adapters/simulator/conformance",
                f"/v1/incidents/{iid}/investigation",
                f"/v1/incidents/{iid}/investigation/metrics",
                f"/v1/incidents/{iid}/assessments",
                f"/v1/incidents/{iid}/capabilities",
                f"/v1/incidents/{iid}/context-manifests",
                f"/v1/incidents/{iid}/effects",
                f"/v1/incidents/{iid}/events",
                f"/v1/incidents/{iid}/evidence",
                f"/v1/incidents/{iid}/hypotheses",
                f"/v1/incidents/{iid}/lineage",
                f"/v1/incidents/{iid}/outcomes",
                f"/v1/incidents/{iid}/plans",
                f"/v1/incidents/{iid}/policy",
                f"/v1/incidents/{iid}/recovery-timing",
                f"/v1/incidents/{iid}/route",
            ):
                resp = await client.get(path, headers=headers)
                assert resp.status_code == 200, (path, resp.status_code, resp.text)
            assert (await client.post(f"/v1/incidents/{iid}/cancel", headers={**headers, "If-Match": '"1"'})).status_code == 202

            idp = await client.post("/v1/security/idp-events", json={})
            assert idp.status_code == 503
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_phase_d_mutation_killer_invariants(sessions_fixture, monkeypatch, tmp_path):
    from sqlalchemy import text

    from backend.adapters.qualification import _check_manifest
    from backend.adapters.simulator import Permit
    from backend.auth import supported_jws_header, verify_bearer
    from backend.effects.gateway import EffectConflict, prepare_receipt
    from backend.investigator.abstain import (
        CalibrationCase,
        assess_decision,
        compute_abstention_risk_score,
    )
    from backend.lineage_projection import (
        rebuild_evidence_page,
        replace_evidence_edges,
        replace_record_edges,
    )
    from backend.models import HypothesisStep, PolicyBundle
    from backend.policy.registry import PolicyConflict, create_rollout, stop_rollout
    from backend.probes.gateway import ProbeDenied, redact_evidence_excerpt
    from backend.routing.decision import select_route

    sessions = sessions_fixture
    # 1. routing budget < 2 => HANDOFF PROBE_BUDGET_INSUFFICIENT
    async with sessions() as s:
        inc = await admit_incident(s, "t1", "mut-route-1", IncidentCreate(target_id="checkout"))
    async with sessions() as s:
        async with s.begin():
            await s.execute(text("INSERT INTO simulator_target (tenant_id, target_id, healthy, version, last_fence) VALUES ('t1', 'checkout', FALSE, 1, 0)"))
    monkeypatch.setattr("backend.routing.decision.get_settings", lambda: Settings(_env_file=None, max_probe_calls_per_incident=1))
    route_low = await select_route(sessions, "t1", inc.id)
    assert route_low.route == "HANDOFF" and route_low.selection_reason == "PROBE_BUDGET_INSUFFICIENT"
    monkeypatch.undo()

    # 2. abstain hard gates & risk score
    assert compute_abstention_risk_score(CalibrationCase("c", "f", "ABSTAIN", 0, 0, False, False, True)) >= 50
    with pytest.raises(ValueError, match="step must be positive"):
        await assess_decision(sessions, "t1", inc.id, 0, [])
    missing_ev = await assess_decision(sessions, "t1", inc.id, 1, [])
    assert missing_ev.outcome == "ABSTAINED" and missing_ev.reason == "MISSING_EVIDENCE"
    async with sessions() as s:
        async with s.begin():
            row = await s.get(type(inc), inc.id)
            row.probe_used = 9
    over_budget = await assess_decision(sessions, "t1", inc.id, 2, [str(uuid4()), str(uuid4())])
    assert over_budget.outcome == "ABSTAINED" and over_budget.reason == "BUDGET_EXHAUSTED"

    # 3. probe redaction text guard
    with pytest.raises(ProbeDenied, match="must be text"):
        redact_evidence_excerpt(123)  # type: ignore[arg-type]

    # 4. effects expected_version conflict
    p1 = Permit(tenant_id="t1", target_id="checkout", incident_id=inc.id, action_digest="b" * 64, fence=1, expected_version=1, expires_at=datetime.now(UTC) + timedelta(minutes=5))
    p2 = Permit(tenant_id="t1", target_id="checkout", incident_id=inc.id, action_digest="b" * 64, fence=1, expected_version=2, expires_at=datetime.now(UTC) + timedelta(minutes=5))
    await prepare_receipt(sessions, p1)
    with pytest.raises(EffectConflict, match="reused"):
        await prepare_receipt(sessions, p2)

    # 5. policy registry non-DRAFT bundle & invalid stop_rollout action
    async with sessions() as s:
        async with s.begin():
            b = PolicyBundle(id=uuid4(), tenant_id="t1", candidate_id=uuid4(), evaluation_manifest_id=uuid4(), content_digest="e" * 64, content={}, state="ROLLED_BACK")
            s.add(b)
            bid = b.id
    with pytest.raises(PolicyConflict, match="draft bundle"):
        async with sessions() as s:
            await create_rollout(s, "t1", bid, 2)
    with pytest.raises(PolicyConflict, match="invalid rollout"):
        async with sessions() as s:
            await stop_rollout(s, "t1", uuid4(), 1, "ACTIVE")

    # 6. auth header none alg + malformed shape
    assert supported_jws_header({"alg": "none", "kid": "k1"}) is False
    with pytest.raises(ValueError, match="invalid token shape"):
        verify_bearer("not-a-jwt", Settings(_env_file=None))

    # 7. lineage_projection bounds & is_new mismatch
    async with sessions() as s:
        with pytest.raises(ValueError, match="causal projection source"):
            await replace_record_edges(s, "t1", inc.id, "bogus", inc)
        with pytest.raises(ValueError, match="evidence projection source"):
            await replace_evidence_edges(s, "t1", inc.id, "effect", inc)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="causal projection page"):
            await rebuild_evidence_page(s, "t1", inc.id, "hypothesis", limit=21)
        wrong_step = HypothesisStep(id=uuid4(), incident_id=uuid4(), step_no=1, model_id="m", prompt_version="p", evidence_ids=[], cause_scores={}, probe_id="simulator.health", decision="ABSTAINED")
        with pytest.raises(ValueError, match="source scope"):
            await replace_record_edges(s, "t1", inc.id, "hypothesis", wrong_step, is_new=True)

    # 8. qualification _check_manifest independent of OS O_NOFOLLOW
    from tests.test_external_adapter_qualification import frozen_qualification
    manifest, _, _, _ = frozen_qualification(tmp_path)
    manifest["scenarios"][0]["oracle_queries"] = 0
    with pytest.raises(ValueError, match="postcondition"):
        _check_manifest(manifest)
