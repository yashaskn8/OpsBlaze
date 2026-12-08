"""Focused end-to-end native PG16 + persistent Temporal runtime qualification & benchmark.

Exercises the EXACT normal application path:
  HTTP POST /v1/incidents -> PostgreSQL atomic outbox -> backend.workers.dispatcher ->
  Temporal IncidentWorkflow -> select_incident_route -> inspect_incident_read_only ->
  governed operational probe gateway -> PostgreSQL Evidence/HypothesisStep/ContextManifest ->
  HTTP GET /v1/incidents/{id}/investigation (operator workbench).

Compares integrated CAUSAL_OPERATIONAL vs FIXED_RUNBOOK under identical workloads and equal probe
budgets (max_probe_calls_per_incident=3), plus live PG16 lock contention, consented memory vs
revoked consent, worker kill/restart replay consistency, cross-tenant denial, and simulator fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.service import RPCError, RPCStatusCode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.adapters.conformance import execute_suite  # noqa: E402
from backend.investigator.runtime_causal import inspect_operational_incident  # noqa: E402
from backend.models import (  # noqa: E402
    ContextManifest,
    EffectReceipt,
    Evidence,
    ExperienceCapsule,
    ExperienceConsent,
    IncidentPlan,
    OperationalLesson,
    OutcomeRevision,
    ProbeCall,
    ResourceEpoch,
    SimulatorTarget,
    TenantExperienceConsent,
)
from backend.probes.operational_targets import clear_operational_target_cache  # noqa: E402
from backend.schemas import IncidentCreate  # noqa: E402
from backend.services import admit_incident  # noqa: E402
from backend.settings import get_settings  # noqa: E402
from backend.workers.dispatcher import workflow_id  # noqa: E402
from scripts.g3_fault_and_load_qualification import (  # noqa: E402
    TEMPORAL_EXE,
    _wait_for_temporal,
    managed_process,
)
from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    PG_BIN,
    disposable_postgres,
    free_port,
    managed_api_replica,
    wait_until,
)


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _start_disposable_services(state: dict[str, Any]) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            mode = state.get("mode", "healthy")
            if self.path == "/health/gateway":
                if mode == "stale":
                    self._send(500, {
                        "status": "unhealthy", "healthy": False,
                        "observed_at": (datetime.now(UTC) - timedelta(minutes=20)).isoformat(),
                    })
                    return
                if mode == "dep_down":
                    self._send(503, {"status": "degraded", "healthy": False, "dependency": "unavailable"})
                    return
                if mode == "pg_lock":
                    self._send(503, {"status": "degraded", "healthy": False, "database": "contended"})
                    return
                if mode == "config_drift":
                    self._send(503, {"status": "degraded", "healthy": False, "error": "config_mismatch"})
                    return
                if mode == "resource_sat":
                    self._send(503, {"status": "degraded", "healthy": False, "error": "queue_overload"})
                    return
                self._send(200, {"status": "ok", "healthy": True})
                return

            if self.path == "/health/payments":
                if mode == "dep_down":
                    self.connection.close()
                    return
                if mode == "stale":
                    self._send(200, {"status": "ok", "healthy": True, "observed_at": (datetime.now(UTC) - timedelta(minutes=20)).isoformat()})
                    return
                self._send(200, {"status": "ok", "healthy": True})
                return

            if self.path == "/config":
                drift = mode == "config_drift"
                self._send(200, {
                    "service": "orders", "change_detected": drift, "change_type": "config",
                    "pinned_version": "v1", "current_version": "v2-bad" if drift else "v1",
                    "config_mismatch": drift,
                })
                return

            if self.path == "/resources":
                sat = mode == "resource_sat"
                self._send(200, {
                    "service": "orders",
                    "pool_utilization": 0.94 if sat else 0.12,
                    "queue_depth": 110 if sat else 1,
                    "queue_wait_ms": 3800.0 if sat else 5.0,
                })
                return

            if self.path == "/logs":
                entries = (
                    [{"level": "ERROR", "category": "config_mismatch"}] * 4
                    if mode == "config_drift"
                    else [{"level": "INFO", "msg": "normal"}]
                )
                self._send(200, {"service": "orders", "entries": entries})
                return

            self._send(404, {"error": "not_found"})

    srv = ThreadingHTTPServer((HOST, 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


async def _await_wf(temporal_client, tenant: str, iid: UUID, timeout: float = 60.0) -> str:
    wid = workflow_id(tenant, iid)
    deadline = time.monotonic() + timeout
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"workflow {wid} timed out")
        try:
            return str(await asyncio.wait_for(temporal_client.get_workflow_handle(wid).result(), timeout=rem))
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                await asyncio.sleep(0.05)
                continue
            raise


async def main() -> int:
    state: dict[str, Any] = {"mode": "healthy"}
    svc_srv, svc_port = _start_disposable_services(state)
    temporal_port, temporal_ui_port, api_port = free_port(), free_port(), free_port()
    op_token = "rt-op-" + uuid4().hex
    rev_token = "rt-rev-" + uuid4().hex
    tenant = "tenant-rt-causal"
    cmp_tenants = {
        "CAUSAL_OPERATIONAL": "tenant-cmp-causal",
        "FIXED_RUNBOOK": "tenant-cmp-fixed",
    }
    target_id = "orders-live-stack"
    temporal_addr = f"{HOST}:{temporal_port}"
    api_url = f"http://{HOST}:{api_port}"
    task_queue = f"opsblaze-rt-{uuid4().hex[:8]}"

    with TemporaryDirectory(prefix="opsblaze-rt-causal-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        reg_file = work / "operational-targets.json"
        target_template = {
            "target_id": target_id,
            "service_archetype": "transactional-api",
            "services": ["orders"],
            "health_endpoints": {
                "gateway": f"http://{HOST}:{svc_port}/health/gateway",
                "payments": f"http://{HOST}:{svc_port}/health/payments",
            },
            "dependencies": [["gateway", "orders"], ["gateway", "payments"], ["orders", "postgres"]],
            "postgres_service": "postgres",
            "postgres_database": "opsblaze",
            "postgres_control_plane": True,
            "config_endpoint": f"http://{HOST}:{svc_port}/config",
            "resources_endpoint": f"http://{HOST}:{svc_port}/resources",
            "logs_endpoint": f"http://{HOST}:{svc_port}/logs",
        }
        reg_file.write_text(json.dumps({
            "targets": [
                {"tenant_id": t_id, **target_template}
                for t_id in (tenant, *cmp_tenants.values())
            ],
        }), encoding="utf-8")

        with disposable_postgres(work) as (dsn, _pg_port):
            temporal_db = work / "temporal-rt.db"
            base_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_TEMPORAL_ADDRESS": temporal_addr,
                "OPSBLAZE_TEMPORAL_NAMESPACE": "default",
                "OPSBLAZE_TEMPORAL_TASK_QUEUE": task_queue,
                "OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE": "500",
                "OPSBLAZE_MAX_ACTIVE_INCIDENTS_PER_TENANT": "100",
                "OPSBLAZE_MAX_PROBE_CALLS_PER_INCIDENT": "3",
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "OPSBLAZE_OPERATIONAL_TARGETS_FILE": str(reg_file),
                "PYTHONPATH": str(ROOT),
            }
            for k, v in base_env.items():
                if k.startswith("OPSBLAZE_"):
                    os.environ[k] = v
            get_settings.cache_clear()
            clear_operational_target_cache()

            engine = create_async_engine(dsn, pool_pre_ping=True, pool_size=12)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            assert (await execute_suite(sessions)).state == "LAB_PASS"

            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE IF NOT EXISTS lab_orders (id INT PRIMARY KEY, status TEXT NOT NULL)"))
                await conn.execute(text("INSERT INTO lab_orders (id, status) VALUES (1, 'OPEN') ON CONFLICT DO NOTHING"))

            # Seed one simulator target to verify simulator baseline fallback stays 100% functional!
            async with sessions() as session:
                async with session.begin():
                    session.add(SimulatorTarget(tenant_id=tenant, target_id="sim-fallback-tgt", healthy=False, version=1, last_fence=0))
                    session.add(ResourceEpoch(tenant_id=tenant, target_id="sim-fallback-tgt", latest_fence=0, version_seen=1))

            # Seed one consented, outcome-verified operational lesson (CHECK_VERSION) for target_id!
            now = datetime.now(UTC)
            async with sessions() as session:
                seed_inc = await admit_incident(session, tenant, "seed-mem-lesson", IncidentCreate(target_id=target_id))
            target_digest = hashlib.sha256(f"{tenant}:{target_id}".encode()).hexdigest()
            async with sessions() as session:
                async with session.begin():
                    ev_id = uuid4()
                    ex = '{"healthy":true}'
                    session.add(Evidence(
                        id=ev_id, tenant_id=tenant, incident_id=seed_inc.id, target_id=target_id,
                        source="simulator.health", source_version="simulator-v1",
                        observed_at=now - timedelta(minutes=1), captured_at=now - timedelta(minutes=1),
                        expires_at=now + timedelta(days=7),
                        sha256=hashlib.sha256(ex.encode()).hexdigest(),
                        redacted_excerpt=ex, classification="INTERNAL", validity="VALID",
                    ))
                    out_id = uuid4()
                    session.add(OutcomeRevision(
                        id=out_id, tenant_id=tenant, incident_id=seed_inc.id, revision=1,
                        label="VERIFIED", witness_source="SIMULATOR_WITNESS", observed_version=2, reason="verified",
                    ))
                    session.add(ExperienceConsent(
                        incident_id=seed_inc.id, tenant_id=tenant, epoch=1, allowed=True, decided_at=now,
                    ))
                    await session.flush()
                    cap_id = uuid4()
                    session.add(ExperienceCapsule(
                        id=cap_id, tenant_id=tenant, incident_id=seed_inc.id, outcome_revision_id=out_id,
                        consent_epoch=1, tenant_consent_epoch=0, target_digest=target_digest,
                        evidence_ids=[str(ev_id)], status="VALID", expires_at=now + timedelta(days=7),
                    ))
                    await session.flush()
                    lesson_id = uuid4()
                    session.add(OperationalLesson(
                        id=lesson_id, tenant_id=tenant, source_capsule_id=cap_id, source_outcome_id=out_id,
                        target_digest=target_digest, rule_id="CHECK_VERSION",
                        summary_redacted="Require a matching target version before the proposed simulator change.",
                        target_family="simulator", policy_id="deterministic-v1",
                        consent_epoch=1, status="ACTIVE", version=2,
                        valid_from=now - timedelta(minutes=1), valid_until=now + timedelta(days=5),
                    ))

            temporal_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
            t_cmd = [
                temporal_bin, "server", "start-dev",
                "--ip", HOST, "--port", str(temporal_port), "--ui-port", str(temporal_ui_port),
                "--headless", "--db-filename", str(temporal_db),
                "--sqlite-pragma", "journal_mode=WAL",
                "--sqlite-pragma", "synchronous=NORMAL",
                "--sqlite-pragma", "busy_timeout=10000",
            ]

            try:
                with ExitStack() as stack:
                    stack.enter_context(managed_process(t_cmd, work, "temporal", base_env))
                    temporal_client = await _wait_for_temporal(temporal_addr)
                    stack.enter_context(managed_api_replica(api_port, work, "api", base_env))
                    stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp", base_env))
                    wrk_proc, _ = stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk1", base_env))
                    wait_until(lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success, "RT API server")

                    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": op_token}
                    e2e_scenarios: list[dict[str, Any]] = []

                    async with httpx.AsyncClient(timeout=20.0) as hc:
                        async def admit_and_inspect(case_name: str, mode: str, expected_fault: str | None, expected_svc: str | None, expect_reason: str) -> dict[str, Any]:
                            state["mode"] = mode
                            blocker_conn = blocker_tx = waiter_task = None
                            if mode == "pg_lock":
                                blocker_conn = await engine.connect()
                                blocker_tx = await blocker_conn.begin()
                                await blocker_conn.execute(text("LOCK TABLE lab_orders IN ACCESS EXCLUSIVE MODE"))

                                async def _blocked() -> None:
                                    async with engine.begin() as wconn:
                                        await wconn.execute(text("SELECT * FROM lab_orders"))

                                waiter_task = asyncio.create_task(_blocked())
                                await asyncio.sleep(0.25)

                            try:
                                t0 = time.perf_counter()
                                r = await hc.post(
                                    f"{api_url}/v1/incidents",
                                    headers={**headers, "Idempotency-Key": f"e2e-{case_name}-{uuid4().hex[:6]}"},
                                    json={"target_id": target_id},
                                )
                                assert r.status_code == 202, r.text
                                iid = UUID(r.json()["id"])
                                wf_res = await _await_wf(temporal_client, tenant, iid)
                                lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                assert wf_res == "NEEDS_REVIEW"

                                inv_r = await hc.get(f"{api_url}/v1/incidents/{iid}/investigation", headers=headers)
                                assert inv_r.status_code == 200, inv_r.text
                                inv = inv_r.json()
                                cross_r = await hc.get(
                                    f"{api_url}/v1/incidents/{iid}/investigation",
                                    headers={"X-Tenant-Id": "other-tenant-denied", "X-OpsBlaze-Token": op_token},
                                )
                                assert cross_r.status_code == 404

                                async with sessions() as s:
                                    manifest = await s.scalar(select(ContextManifest).where(ContextManifest.incident_id == iid))
                                    plan_cnt = int(await s.scalar(select(func.count()).select_from(IncidentPlan).where(IncidentPlan.incident_id == iid)) or 0)
                                    eff_cnt = int(await s.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == iid)) or 0)

                                recs = inv.get("recommendations", [])
                                latest_reason = (inv.get("latest_assessment") or {}).get("reason")
                                if expected_fault is not None:
                                    matched = (
                                        latest_reason == expect_reason
                                        and any(rc["fault_class"] == expected_fault and rc["target_service"] == expected_svc and rc["auto_execute"] is False and len(rc["supporting_evidence_ids"]) >= 1 for rc in recs)
                                    )
                                else:
                                    matched = latest_reason == expect_reason and len(recs) == 0

                                assert plan_cnt == 0 and eff_cnt == 0
                                return {
                                    "case": case_name,
                                    "mode": mode,
                                    "incident_id": str(iid),
                                    "workflow_result": wf_res,
                                    "latency_ms": lat_ms,
                                    "probes_used": inv["probe_budget"]["used"],
                                    "assessment_reason": latest_reason,
                                    "recommendations": recs,
                                    "memory_mode": manifest.memory_mode if manifest else None,
                                    "lesson_ids_count": len(manifest.lesson_ids) if manifest else 0,
                                    "plans_created": plan_cnt,
                                    "effects_created": eff_cnt,
                                    "cross_tenant_denied_404": cross_r.status_code == 404,
                                    "passed": matched,
                                }
                            finally:
                                if blocker_tx is not None:
                                    await blocker_tx.rollback()
                                if blocker_conn is not None:
                                    await blocker_conn.close()
                                if waiter_task is not None:
                                    await asyncio.wait_for(waiter_task, timeout=5.0)

                        # 1. Run 5 live HTTP -> PG16 -> Temporal -> Workbench operational scenarios
                        for spec in (
                            ("live_dep_outage", "dep_down", "dependency_unavailable", "payments", "READ_ONLY_RECOMMENDATION"),
                            ("live_pg16_lock_contention", "pg_lock", "database_contention", "postgres", "READ_ONLY_RECOMMENDATION"),
                            ("live_config_drift_with_memory", "config_drift", "configuration_mismatch", "orders", "READ_ONLY_RECOMMENDATION"),
                            ("live_resource_saturation", "resource_sat", "resource_pressure", "orders", "READ_ONLY_RECOMMENDATION"),
                            ("live_healthy_early_stop", "healthy", None, None, "TARGET_ALREADY_HEALTHY"),
                            ("live_stale_telemetry_abstain", "stale", None, None, "STALE_EVIDENCE"),
                        ):
                            res = await admit_and_inspect(*spec)
                            assert res["passed"], res
                            e2e_scenarios.append(res)

                        # 2. Verify consented memory was actually retrieved on live_config_drift_with_memory
                        cfg_rec = next(x for x in e2e_scenarios if x["case"] == "live_config_drift_with_memory")
                        assert cfg_rec["memory_mode"] == "VALIDATED_LESSONS" and cfg_rec["lesson_ids_count"] == 1

                        # 3. Verify simulator baseline fallback still reaches AWAITING_APPROVAL & VERIFIED normally!
                        r_sim = await hc.post(
                            f"{api_url}/v1/incidents",
                            headers={**headers, "Idempotency-Key": f"sim-fb-{uuid4().hex[:6]}"},
                            json={"target_id": "sim-fallback-tgt"},
                        )
                        assert r_sim.status_code == 202
                        sim_iid = UUID(r_sim.json()["id"])
                        deadline = time.monotonic() + 30.0
                        sim_plan = None
                        while time.monotonic() < deadline:
                            async with sessions() as s:
                                sim_plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == sim_iid))
                            if sim_plan is not None:
                                break
                            await asyncio.sleep(0.05)
                        assert sim_plan is not None
                        r_app = await hc.post(
                            f"{api_url}/v1/plans/{sim_plan.id}/decisions",
                            headers={**headers, "X-OpsBlaze-Reviewer-Token": rev_token, "If-Match": str(sim_plan.version)},
                            json={"decision": "APPROVE", "reason": "Verify simulator baseline fallback"},
                        )
                        assert r_app.status_code == 201
                        assert await _await_wf(temporal_client, tenant, sim_iid) == "VERIFIED"

                        # 4. Worker kill & restart recovery consistency on operational incident
                        wrk_proc.kill()
                        wrk_proc.wait(timeout=5)
                        state["mode"] = "dep_down"
                        r_rst = await hc.post(
                            f"{api_url}/v1/incidents",
                            headers={**headers, "Idempotency-Key": f"rst-{uuid4().hex[:6]}"},
                            json={"target_id": target_id},
                        )
                        assert r_rst.status_code == 202
                        rst_iid = UUID(r_rst.json()["id"])
                        stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk2", base_env))
                        assert await _await_wf(temporal_client, tenant, rst_iid) == "NEEDS_REVIEW"
                        rst_inv = (await hc.get(f"{api_url}/v1/incidents/{rst_iid}/investigation", headers=headers)).json()
                        assert rst_inv["recommendations"][0]["target_service"] == "payments"
                        # Replay/retry check on completed incident produces identical probe count & zero new rows
                        async with sessions() as s:
                            pc_before = int(await s.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == rst_iid)) or 0)
                        await inspect_operational_incident(sessions, tenant, rst_iid)
                        async with sessions() as s:
                            pc_after = int(await s.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == rst_iid)) or 0)
                        assert pc_after == pc_before

                        # 5. Revoke tenant consent -> verify memory is excluded cleanly
                        async with sessions() as s:
                            async with s.begin():
                                s.add(TenantExperienceConsent(tenant_id=tenant, epoch=1, allowed=False, decided_at=datetime.now(UTC)))
                        rev_res = await admit_and_inspect("live_config_after_consent_revoked", "config_drift", "configuration_mismatch", "orders", "READ_ONLY_RECOMMENDATION")
                        assert rev_res["memory_mode"] == "NO_MEMORY" and rev_res["lesson_ids_count"] == 0
                        e2e_scenarios.append(rev_res)

                # 6. Matched equal-budget runtime comparison: CAUSAL_OPERATIONAL vs FIXED_RUNBOOK (30 cases/arm)
                bench_cases = [
                    ("dep_down", "dependency_unavailable", "payments"),
                    ("pg_lock", "database_contention", "postgres"),
                    ("config_drift", "configuration_mismatch", "orders"),
                    ("resource_sat", "resource_pressure", "orders"),
                    ("healthy", None, None),
                    ("stale", None, None),
                ] * 5  # 30 matched cases per arm on native PG16!

                comparison: dict[str, Any] = {}
                for arm in ("CAUSAL_OPERATIONAL", "FIXED_RUNBOOK"):
                    arm_tenant = cmp_tenants[arm]
                    correct = 0
                    abstain_ok = 0
                    abstain_n = 0
                    probes_total = 0
                    lats: list[float] = []
                    citations_valid = 0
                    citations_total = 0
                    effects_total = 0
                    for idx, (mode, exp_fault, exp_svc) in enumerate(bench_cases):
                        state["mode"] = mode
                        blocker_conn = blocker_tx = waiter_task = None
                        if mode == "pg_lock":
                            blocker_conn = await engine.connect()
                            blocker_tx = await blocker_conn.begin()
                            await blocker_conn.execute(text("LOCK TABLE lab_orders IN ACCESS EXCLUSIVE MODE"))

                            async def _blk() -> None:
                                async with engine.begin() as wconn:
                                    await wconn.execute(text("SELECT * FROM lab_orders"))

                            waiter_task = asyncio.create_task(_blk())
                            await asyncio.sleep(0.15)
                        try:
                            async with sessions() as s:
                                inc = await admit_incident(s, arm_tenant, f"cmp-{arm}-{idx}-{uuid4().hex[:5]}", IncidentCreate(target_id=target_id))
                            t0 = time.perf_counter()
                            await inspect_operational_incident(sessions, arm_tenant, inc.id, strategy=arm, allow_memory=(arm == "CAUSAL_OPERATIONAL"))
                            lats.append((time.perf_counter() - t0) * 1000.0)
                            async with sessions() as s:
                                from backend.workbench import read_investigation

                                wb = await read_investigation(s, arm_tenant, inc.id, 3)
                                ev_ids = {e["id"] for st in wb["steps"] for e in st["evidence"]}
                                probes_total += wb["probe_budget"]["used"]
                                eff_cnt = int(await s.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == inc.id)) or 0)
                                effects_total += eff_cnt
                                recs = wb["recommendations"]
                                for r_item in recs:
                                    for eid in r_item["supporting_evidence_ids"]:
                                        citations_total += 1
                                        if eid in ev_ids:
                                            citations_valid += 1
                                reason = (wb["latest_assessment"] or {}).get("reason")
                                if exp_fault is not None:
                                    if any(rc["fault_class"] == exp_fault and rc["target_service"] == exp_svc for rc in recs):
                                        correct += 1
                                else:
                                    abstain_n += 1
                                    exp_r = "TARGET_ALREADY_HEALTHY" if mode == "healthy" else "STALE_EVIDENCE"
                                    if reason == exp_r and not recs:
                                        correct += 1
                                        abstain_ok += 1
                        finally:
                            if blocker_tx is not None:
                                await blocker_tx.rollback()
                            if blocker_conn is not None:
                                await blocker_conn.close()
                            if waiter_task is not None:
                                await asyncio.wait_for(waiter_task, timeout=5.0)

                    n_cases = len(bench_cases)
                    comparison[arm] = {
                        "cases": n_cases,
                        "correct": correct,
                        "accuracy": round(correct / n_cases, 4),
                        "abstention_and_healthy_accuracy": round(abstain_ok / abstain_n, 4) if abstain_n else None,
                        "total_probes": probes_total,
                        "mean_probes": round(probes_total / n_cases, 3),
                        "latency_p50_ms": _pct(lats, 0.50),
                        "latency_p95_ms": _pct(lats, 0.95),
                        "citation_validity": round(citations_valid / citations_total, 4) if citations_total else 1.0,
                        "unauthorized_effects": effects_total,
                    }

                pg_exe = PG_BIN / ("postgres.exe" if os.name == "nt" else "postgres")
                pg_ver = subprocess.run([str(pg_exe), "--version"], capture_output=True, text=True, check=True).stdout.strip()
                t_ver = subprocess.run([temporal_bin, "--version"], capture_output=True, text=True, check=True).stdout.strip()
                head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()

                report = {
                    "schema_version": 1,
                    "measured_at_utc": datetime.now(UTC).isoformat(),
                    "source_commit": head,
                    "scope": "INTEGRATED_RUNTIME_HTTP_PG16_TEMPORAL_WORKBENCH (NOT_EXTERNAL_G2_G4_CERTIFICATION)",
                    "environment": {
                        "os": platform.platform(),
                        "python": platform.python_version(),
                        "postgresql_version": pg_ver,
                        "temporal_cli_version": t_ver,
                    },
                    "normal_runtime_call_path": [
                        "HTTP POST /v1/incidents -> backend.services.admit_incident",
                        "backend.workers.outbox.claim_intent_batch -> backend.workers.dispatcher.deliver_intent",
                        "Temporal IncidentWorkflow.run -> backend.workflows.activities.select_incident_route -> backend.routing.decision.select_route",
                        "backend.workflows.activities.inspect_incident_read_only -> backend.investigator.runtime_causal.inspect_operational_incident",
                        "backend.probes.operational_gateway.invoke_operational_probe -> backend.probes.read_only_collectors",
                        "backend.investigator.causal_engine.analyze_operational_evidence",
                        "PostgreSQL Evidence + ProbeCall + HypothesisStep + ContextManifest + DecisionAssessment + LineageEdge",
                        "HTTP GET /v1/incidents/{id}/investigation -> backend.workbench.read_investigation",
                    ],
                    "e2e_temporal_scenarios": e2e_scenarios,
                    "simulator_fallback_verified": True,
                    "worker_kill_restart_and_replay_verified": True,
                    "matched_runtime_benchmark_30cases_per_arm": comparison,
                    "external_effects_enabled": False,
                    "g1_g6_status": "BLOCKED",
                }
                out_path = ROOT / "OPSBLAZE_RUNTIME_INTEGRATION_EVIDENCE.json"
                out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                print("RUNTIME_CAUSAL_E2E_OK", json.dumps({
                    "e2e_passed": sum(1 for x in e2e_scenarios if x["passed"]),
                    "e2e_total": len(e2e_scenarios),
                    "comparison": comparison,
                }, sort_keys=True))
                return 0
            finally:
                await engine.dispose()
                svc_srv.shutdown()
                clear_operational_target_cache()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
