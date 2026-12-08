"""Focused live defensive runtime qualification benchmark (R01-R11) on native PG16 + Temporal.

Exercises the normal HTTP -> outbox -> dispatcher -> Temporal IncidentWorkflow -> select_route ->
inspect_incident_read_only -> operational_gateway -> causal_engine -> PostgreSQL -> workbench path
using native PostgreSQL 16, persistent Temporal, a dedicated read-only target PostgreSQL database
(`opsblaze_target_lab`, separate from the OpsBlaze control-plane DB, observed via narrowly scoped
read-only role `opsblaze_ro_observer`), and authorized disposable loopback HTTP services.

Outputs `OPSBLAZE_DEFENSIVE_RUNTIME_QUALIFICATION.json`.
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
from urllib.parse import urlparse, urlunparse
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.service import RPCError, RPCStatusCode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.adapters.conformance import execute_suite  # noqa: E402
from backend.investigator.runtime_causal import (  # noqa: E402
    _evidence_rows_to_records,
    inspect_operational_incident,
)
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
from backend.probes.operational_gateway import recover_abandoned_reservations  # noqa: E402
from backend.probes.operational_targets import clear_operational_target_cache, get_operational_target  # noqa: E402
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
    return round(ordered[idx], 2)


def _rss_mb() -> float:
    try:
        if os.name == "nt":
            import ctypes

            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            handle = k32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
        else:
            import resource

            return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)
    except Exception:  # noqa: BLE001
        return 0.0
    return 0.0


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
            if self.path == "/health/secondary":
                self._send(200, {"status": "ok", "healthy": True})
                return
            if self.path == "/health/gateway":
                if mode == "oversized":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    chunk = b'{"status":"ok","pad":"' + (b"A" * 2048)
                    for _ in range(8):
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except OSError:
                            break
                    return
                if mode == "ambiguous_200":
                    self._send(200, {})
                    return
                if mode == "clock_skew":
                    self._send(200, {
                        "status": "ok", "healthy": True,
                        "observed_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    })
                    return
                if mode == "stale":
                    self._send(500, {
                        "status": "unhealthy", "healthy": False,
                        "observed_at": (datetime.now(UTC) - timedelta(minutes=20)).isoformat(),
                    })
                    return
                if mode == "dep_down":
                    self._send(503, {"status": "degraded", "healthy": False, "dependency": "unavailable"})
                    return
                if mode in {"pg_lock", "cp_lock_only"}:
                    self._send(503, {"status": "degraded", "healthy": False, "database": "contended"})
                    return
                if mode == "config_drift":
                    self._send(503, {"status": "degraded", "healthy": False, "error": "config_mismatch"})
                    return
                if mode == "resource_sat":
                    self._send(503, {"status": "degraded", "healthy": False, "error": "queue_overload"})
                    return
                if mode == "slow_conc":
                    time.sleep(0.25)
                    self._send(200, {"status": "ok", "healthy": True})
                    return
                self._send(200, {"status": "ok", "healthy": True})
                return

            if self.path == "/health/payments":
                if mode == "dep_down":
                    self.connection.close()
                    return
                if mode == "stale":
                    self._send(200, {
                        "status": "ok", "healthy": True,
                        "observed_at": (datetime.now(UTC) - timedelta(minutes=20)).isoformat(),
                    })
                    return
                if mode in {"ambiguous_200", "oversized", "clock_skew"}:
                    self._send(200, {})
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
                # Intentionally omit cpu_utilization & memory_utilization to test R10 (must stay None, not 0.0).
                self._send(200, {
                    "service": "orders",
                    "pool_utilization": 0.94 if sat else 0.12,
                    "queue_depth": 110 if sat else 1,
                    "queue_wait_ms": 3800.0 if sat else 5.0,
                })
                return

            if self.path == "/logs":
                entries = (
                    [{"level": "ERROR", "category": "config_mismatch", "timestamp": (datetime.now(UTC) - timedelta(seconds=10)).isoformat()}] * 4
                    if mode == "config_drift"
                    else [{"level": "INFO", "msg": "normal"}]
                )
                self._send(200, {"service": "orders", "entries": entries})
                return

            self._send(404, {"error": "not_found"})

    srv = ThreadingHTTPServer((HOST, 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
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


def _derive_dsn(base_dsn: str, *, user: str, password: str, database: str) -> str:
    parsed = urlparse(base_dsn)
    netloc = f"{user}:{password}@{parsed.hostname}:{parsed.port}"
    return urlunparse((parsed.scheme, netloc, f"/{database}", "", "", ""))


async def main() -> int:
    state: dict[str, Any] = {"mode": "healthy"}
    svc_srv, svc_port = _start_disposable_services(state)
    temporal_port, temporal_ui_port, api_port = free_port(), free_port(), free_port()
    op_token = "def-op-" + uuid4().hex
    rev_token = "def-rev-" + uuid4().hex
    ro_pass = "ro_" + uuid4().hex[:16]
    tenant = "tenant-def-rt"
    target_id = "orders-live-stack"
    secondary_target = "secondary-unblocked"
    temporal_addr = f"{HOST}:{temporal_port}"
    api_url = f"http://{HOST}:{api_port}"
    task_queue = f"opsblaze-def-{uuid4().hex[:8]}"

    with TemporaryDirectory(prefix="opsblaze-def-rt-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        reg_file = work / "operational-targets.json"
        target_doc = {
            "targets": [
                {
                    "tenant_id": tenant,
                    "target_id": target_id,
                    "service_archetype": "transactional-api",
                    "services": ["orders"],
                    "health_endpoints": {
                        "gateway": f"http://{HOST}:{svc_port}/health/gateway",
                        "payments": f"http://{HOST}:{svc_port}/health/payments",
                    },
                    "dependencies": [["gateway", "orders"], ["gateway", "payments"], ["orders", "postgres"]],
                    "postgres_service": "postgres",
                    "postgres_database": "opsblaze_target_lab",
                    "postgres_dsn_env": "OPSBLAZE_OPS_PG_TARGET_LAB",
                    "config_endpoint": f"http://{HOST}:{svc_port}/config",
                    "resources_endpoint": f"http://{HOST}:{svc_port}/resources",
                    "logs_endpoint": f"http://{HOST}:{svc_port}/logs",
                },
                {
                    "tenant_id": tenant,
                    "target_id": secondary_target,
                    "service_archetype": "edge-health",
                    "health_endpoints": {
                        "secondary": f"http://{HOST}:{svc_port}/health/secondary",
                    },
                },
            ],
        }
        reg_file.write_text(json.dumps(target_doc), encoding="utf-8")

        with disposable_postgres(work) as (cp_dsn, _pg_port):
            # R04: Create a genuinely separate target PostgreSQL database (`opsblaze_target_lab`)
            # and a narrowly scoped read-only observation role (`opsblaze_ro_observer`).
            cp_engine = create_async_engine(cp_dsn, pool_pre_ping=True, pool_size=12)
            async with cp_engine.connect() as admin_conn:
                ac = await admin_conn.execution_options(isolation_level="AUTOCOMMIT")
                await ac.execute(text("CREATE DATABASE opsblaze_target_lab"))
                await ac.execute(text(f"CREATE ROLE opsblaze_ro_observer LOGIN PASSWORD '{ro_pass}'"))
                await ac.execute(text("GRANT CONNECT ON DATABASE opsblaze_target_lab TO opsblaze_ro_observer"))
                await ac.execute(text("GRANT pg_read_all_stats TO opsblaze_ro_observer"))

            target_admin_dsn = _derive_dsn(cp_dsn, user=urlparse(cp_dsn).username or "postgres", password=urlparse(cp_dsn).password or "", database="opsblaze_target_lab")
            target_ro_dsn = _derive_dsn(cp_dsn, user="opsblaze_ro_observer", password=ro_pass, database="opsblaze_target_lab")

            target_engine = create_async_engine(target_admin_dsn, pool_pre_ping=True, pool_size=6)
            async with target_engine.begin() as tconn:
                await tconn.execute(text("CREATE TABLE IF NOT EXISTS target_orders (id INT PRIMARY KEY, status TEXT NOT NULL)"))
                await tconn.execute(text("INSERT INTO target_orders (id, status) VALUES (1, 'OPEN') ON CONFLICT DO NOTHING"))
            async with cp_engine.begin() as cconn:
                await cconn.execute(text("CREATE TABLE IF NOT EXISTS cp_lock_probe (id INT PRIMARY KEY)"))
                await cconn.execute(text("INSERT INTO cp_lock_probe (id) VALUES (1) ON CONFLICT DO NOTHING"))

            temporal_db = work / "temporal-def.db"
            base_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": cp_dsn,
                "OPSBLAZE_OPS_PG_TARGET_LAB": target_ro_dsn,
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

            sessions = async_sessionmaker(cp_engine, expire_on_commit=False)
            assert (await execute_suite(sessions)).state == "LAB_PASS"

            # Seed simulator fallback target & one consented operational lesson.
            now = datetime.now(UTC)
            async with sessions() as s:
                async with s.begin():
                    s.add(SimulatorTarget(tenant_id=tenant, target_id="sim-fallback-tgt", healthy=False, version=1, last_fence=0))
                    s.add(ResourceEpoch(tenant_id=tenant, target_id="sim-fallback-tgt", latest_fence=0, version_seen=1))
            async with sessions() as s:
                seed_inc = await admit_incident(s, tenant, "seed-lesson-def", IncidentCreate(target_id=target_id))
            target_digest = hashlib.sha256(f"{tenant}:{target_id}".encode()).hexdigest()
            async with sessions() as s:
                async with s.begin():
                    ev_id, out_id, cap_id, les_id = uuid4(), uuid4(), uuid4(), uuid4()
                    ex = '{"healthy":true}'
                    s.add(Evidence(
                        id=ev_id, tenant_id=tenant, incident_id=seed_inc.id, target_id=target_id,
                        source="simulator.health", source_version="simulator-v1",
                        observed_at=now - timedelta(minutes=1), captured_at=now - timedelta(minutes=1),
                        expires_at=now + timedelta(days=7), sha256=hashlib.sha256(ex.encode()).hexdigest(),
                        redacted_excerpt=ex, classification="INTERNAL", validity="VALID",
                    ))
                    s.add(OutcomeRevision(
                        id=out_id, tenant_id=tenant, incident_id=seed_inc.id, revision=1,
                        label="VERIFIED", witness_source="SIMULATOR_WITNESS", observed_version=2, reason="verified",
                    ))
                    s.add(ExperienceConsent(incident_id=seed_inc.id, tenant_id=tenant, epoch=1, allowed=True, decided_at=now))
                    await s.flush()
                    s.add(ExperienceCapsule(
                        id=cap_id, tenant_id=tenant, incident_id=seed_inc.id, outcome_revision_id=out_id,
                        consent_epoch=1, tenant_consent_epoch=0, target_digest=target_digest,
                        evidence_ids=[str(ev_id)], status="VALID", expires_at=now + timedelta(days=7),
                    ))
                    await s.flush()
                    s.add(OperationalLesson(
                        id=les_id, tenant_id=tenant, source_capsule_id=cap_id, source_outcome_id=out_id,
                        target_digest=target_digest, rule_id="CHECK_VERSION",
                        summary_redacted="Require matching version before change.",
                        target_family="simulator", policy_id="deterministic-v1",
                        consent_epoch=1, status="ACTIVE", version=2,
                        valid_from=now - timedelta(minutes=1), valid_until=now + timedelta(days=5),
                    ))

            temporal_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
            t_cmd = [
                temporal_bin, "server", "start-dev", "--ip", HOST, "--port", str(temporal_port),
                "--ui-port", str(temporal_ui_port), "--headless", "--db-filename", str(temporal_db),
                "--sqlite-pragma", "journal_mode=WAL", "--sqlite-pragma", "synchronous=NORMAL",
                "--sqlite-pragma", "busy_timeout=10000",
            ]

            rss_before = _rss_mb()
            try:
                with ExitStack() as stack:
                    stack.enter_context(managed_process(t_cmd, work, "temporal", base_env))
                    temporal_client = await _wait_for_temporal(temporal_addr)
                    stack.enter_context(managed_api_replica(api_port, work, "api", base_env))
                    stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp", base_env))
                    wrk_proc, _ = stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk1", base_env))
                    wait_until(lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success, "Def API")

                    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": op_token}
                    scenarios: list[dict[str, Any]] = []
                    false_healthy_count = 0
                    unauthorized_effects = 0
                    cross_tenant_leaks = 0
                    dsn_leaks = 0

                    async with httpx.AsyncClient(timeout=25.0) as hc:
                        async def run_case(
                            name: str, mode: str, exp_fault: str | None, exp_svc: str | None,
                            exp_reason: str, *, lock_db: str | None = None,
                        ) -> dict[str, Any]:
                            nonlocal false_healthy_count, unauthorized_effects, cross_tenant_leaks, dsn_leaks
                            state["mode"] = mode
                            b_conn = b_tx = w_task = None
                            if lock_db is not None:
                                eng = target_engine if lock_db == "target" else cp_engine
                                tbl = "target_orders" if lock_db == "target" else "cp_lock_probe"
                                b_conn = await eng.connect()
                                b_tx = await b_conn.begin()
                                await b_conn.execute(text(f"LOCK TABLE {tbl} IN ACCESS EXCLUSIVE MODE"))

                                async def _blk() -> None:
                                    async with eng.begin() as wc:
                                        await wc.execute(text(f"SELECT * FROM {tbl}"))

                                w_task = asyncio.create_task(_blk())
                                await asyncio.sleep(0.25)

                            try:
                                t0 = time.perf_counter()
                                r = await hc.post(
                                    f"{api_url}/v1/incidents",
                                    headers={**headers, "Idempotency-Key": f"def-{name}-{uuid4().hex[:6]}"},
                                    json={"target_id": target_id},
                                )
                                assert r.status_code == 202, r.text
                                iid = UUID(r.json()["id"])
                                wf_res = await _await_wf(temporal_client, tenant, iid)
                                lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                assert wf_res == "NEEDS_REVIEW"

                                inv_r = await hc.get(f"{api_url}/v1/incidents/{iid}/investigation", headers=headers)
                                assert inv_r.status_code == 200
                                inv = inv_r.json()
                                if ro_pass in inv_r.text or "opsblaze_ro_observer" in inv_r.text:
                                    dsn_leaks += 1
                                cross_r = await hc.get(
                                    f"{api_url}/v1/incidents/{iid}/investigation",
                                    headers={"X-Tenant-Id": "other-tenant-denied", "X-OpsBlaze-Token": op_token},
                                )
                                if cross_r.status_code != 404:
                                    cross_tenant_leaks += 1

                                async with sessions() as s:
                                    manifest = await s.scalar(select(ContextManifest).where(ContextManifest.incident_id == iid))
                                    plan_cnt = int(await s.scalar(select(func.count()).select_from(IncidentPlan).where(IncidentPlan.incident_id == iid)) or 0)
                                    eff_cnt = int(await s.scalar(select(func.count()).select_from(EffectReceipt).where(EffectReceipt.incident_id == iid)) or 0)
                                    ev_rows = list((await s.scalars(select(Evidence).where(Evidence.incident_id == iid))).all())
                                unauthorized_effects += plan_cnt + eff_cnt

                                recs = inv.get("recommendations", [])
                                latest_reason = (inv.get("latest_assessment") or {}).get("reason")
                                if mode in {"oversized", "ambiguous_200", "clock_skew", "stale"} and latest_reason == "TARGET_ALREADY_HEALTHY":
                                    false_healthy_count += 1

                                if exp_fault is not None:
                                    passed = (
                                        latest_reason == exp_reason
                                        and any(rc["fault_class"] == exp_fault and rc["target_service"] == exp_svc and rc["auto_execute"] is False for rc in recs)
                                    )
                                else:
                                    passed = latest_reason == exp_reason and len(recs) == 0

                                hyps = inv["steps"][-1]["competing_hypotheses"] if inv.get("steps") else []
                                return {
                                    "case": name, "mode": mode, "incident_id": str(iid),
                                    "latency_ms": lat_ms, "probes_used": inv["probe_budget"]["used"],
                                    "assessment_reason": latest_reason, "recommendations_count": len(recs),
                                    "memory_mode": manifest.memory_mode if manifest else None,
                                    "hypothesis_statuses": [h["status"] for h in hyps],
                                    "hypothesis_roles": [h.get("role") for h in hyps],
                                    "evidence_count": len(ev_rows),
                                    "passed": passed,
                                }
                            finally:
                                if b_tx is not None:
                                    await b_tx.rollback()
                                if b_conn is not None:
                                    await b_conn.close()
                                if w_task is not None:
                                    await asyncio.wait_for(w_task, timeout=5.0)

                        try:
                            # 1. Core 6 scenarios (pg_lock targets SEPARATE opsblaze_target_lab DB via RO role!)
                            for spec in (
                                ("live_dep_outage", "dep_down", "dependency_unavailable", "payments", "READ_ONLY_RECOMMENDATION", None),
                                ("live_target_pg_lock_ro_role", "pg_lock", "database_contention", "postgres", "READ_ONLY_RECOMMENDATION", "target"),
                                ("live_config_drift_memory", "config_drift", "configuration_mismatch", "orders", "READ_ONLY_RECOMMENDATION", None),
                                ("live_resource_saturation", "resource_sat", "resource_pressure", "orders", "READ_ONLY_RECOMMENDATION", None),
                                ("live_healthy_early_stop", "healthy", None, None, "TARGET_ALREADY_HEALTHY", None),
                                ("live_stale_abstain", "stale", None, None, "STALE_EVIDENCE", None),
                            ):
                                res = await run_case(*spec[:5], lock_db=spec[5])
                                assert res["passed"], res
                                scenarios.append(res)

                            # 2. Focused R01, R02, R03, R04, R08, R09 negative controls through full HTTP+Temporal!
                            for spec in (
                                ("r01_oversized_http_stream", "oversized", None, None, "INSUFFICIENT_EVIDENCE", None),
                                ("r02_ambiguous_http_200_empty", "ambiguous_200", None, None, "INSUFFICIENT_EVIDENCE", None),
                                ("r03_future_clock_skew", "clock_skew", None, None, "INSUFFICIENT_EVIDENCE", None),
                                ("r04_cp_lock_not_misattributed", "cp_lock_only", None, None, "INSUFFICIENT_EVIDENCE", "cp"),
                            ):
                                res = await run_case(*spec[:5], lock_db=spec[5])
                                assert res["passed"], res
                                # R08: Verify INSUFFICIENT_EVIDENCE survived end-to-end without becoming REFUTED!
                                assert "INSUFFICIENT_EVIDENCE" in res["hypothesis_statuses"], res
                                assert "INSUFFICIENT_EVIDENCE" in res["hypothesis_roles"], res
                                scenarios.append(res)
                        except Exception:
                            for lf in sorted(work.glob("*.log")):
                                print(f"=== LOG {lf.name} ===\n{lf.read_text(encoding='utf-8', errors='replace')[-2000:]}", flush=True)
                            raise

                        # 3. R10: Verify evidence fidelity on live_resource_saturation (measured latency, unmeasured cpu/mem=None)
                        res_case = next(x for x in scenarios if x["case"] == "live_resource_saturation")
                        cfg = get_operational_target(tenant, target_id)
                        async with sessions() as s:
                            r_rows = list((await s.scalars(select(Evidence).where(Evidence.incident_id == UUID(res_case["incident_id"])))).all())
                        recs_rt, corr_rt = _evidence_rows_to_records(r_rows, expected_revision=cfg.revision if cfg else None)
                        assert not corr_rt
                        res_ev = next(r for r in recs_rt if r.source_kind == "resource_queue_metrics")
                        h_ev = next(r for r in recs_rt if r.source_kind == "service_health")
                        r10_verified = (
                            res_ev.payload["pool_utilization"] == 0.94
                            and res_ev.payload["cpu_utilization"] is None
                            and res_ev.payload["memory_utilization"] is None
                            and isinstance(h_ev.payload["latency_ms"], float)
                        )
                        assert r10_verified

                        # 4. R05: Concurrent native PG16 workload (6 simultaneous admissions across 2 targets)
                        state["mode"] = "slow_conc"
                        t_conc = time.perf_counter()
                        post_resps = await asyncio.gather(*[
                            hc.post(
                                f"{api_url}/v1/incidents",
                                headers={**headers, "Idempotency-Key": f"conc-{i}-{uuid4().hex[:5]}"},
                                json={"target_id": target_id if i < 4 else secondary_target},
                            )
                            for i in range(6)
                        ])
                        conc_ids = [UUID(r.json()["id"]) for r in post_resps]
                        wf_outs = await asyncio.gather(*[_await_wf(temporal_client, tenant, cid) for cid in conc_ids])
                        conc_wall_ms = round((time.perf_counter() - t_conc) * 1000.0, 2)
                        assert all(w == "NEEDS_REVIEW" for w in wf_outs)
                        async with sessions() as s:
                            dangling_reserved = int(await s.scalar(
                                select(func.count()).select_from(ProbeCall).where(ProbeCall.outcome == "RESERVED")
                            ) or 0)
                        assert dangling_reserved == 0

                        # 5. R07 + Worker kill/restart + abandoned RESERVED recovery on native PG16
                        wrk_proc.kill()
                        wrk_proc.wait(timeout=5)
                        state["mode"] = "dep_down"
                        r_rst = await hc.post(
                            f"{api_url}/v1/incidents",
                            headers={**headers, "Idempotency-Key": f"rst-{uuid4().hex[:6]}"},
                            json={"target_id": target_id},
                        )
                        rst_iid = UUID(r_rst.json()["id"])
                        # Seed an expired abandoned RESERVED call on a separate incident to verify native PG recovery
                        async with sessions() as s:
                            ab_inc = await admit_incident(s, tenant, f"ab-{uuid4().hex[:6]}", IncidentCreate(target_id=target_id))
                        ab_call_id = uuid4()
                        async with sessions() as s:
                            async with s.begin():
                                row_inc = await s.get(type(ab_inc), ab_inc.id)
                                row_inc.probe_used = 1
                                s.add(ProbeCall(
                                    id=ab_call_id, incident_id=ab_inc.id, step_no=1, catalog_id="ops.health",
                                    outcome="RESERVED", evidence_id=None, created_at=datetime.now(UTC) - timedelta(seconds=30),
                                ))
                        ab_recovered = await recover_abandoned_reservations(sessions, tenant, ab_inc.id, wait=False)
                        assert ab_recovered == 1

                        stack.enter_context(managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, "wrk2", base_env))
                        assert await _await_wf(temporal_client, tenant, rst_iid) == "NEEDS_REVIEW"
                        async with sessions() as s:
                            pc_before = int(await s.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == rst_iid)) or 0)
                        await inspect_operational_incident(sessions, tenant, rst_iid)
                        async with sessions() as s:
                            pc_after = int(await s.scalar(select(func.count()).select_from(ProbeCall).where(ProbeCall.incident_id == rst_iid)) or 0)
                        assert pc_after == pc_before

                        # 6. Revoke consent -> verify memory excluded on live config drift
                        async with sessions() as s:
                            async with s.begin():
                                s.add(TenantExperienceConsent(tenant_id=tenant, epoch=1, allowed=False, decided_at=datetime.now(UTC)))
                        rev_res = await run_case("live_config_after_consent_revoked", "config_drift", "configuration_mismatch", "orders", "READ_ONLY_RECOMMENDATION")
                        assert rev_res["passed"] and rev_res["memory_mode"] == "NO_MEMORY"
                        scenarios.append(rev_res)

                        # 7. Simulator fallback reaches VERIFIED normally!
                        r_sim = await hc.post(
                            f"{api_url}/v1/incidents",
                            headers={**headers, "Idempotency-Key": f"sim-{uuid4().hex[:6]}"},
                            json={"target_id": "sim-fallback-tgt"},
                        )
                        sim_iid = UUID(r_sim.json()["id"])
                        sim_plan = None
                        deadline = time.monotonic() + 30.0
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
                            json={"decision": "APPROVE", "reason": "Verify simulator fallback"},
                        )
                        assert r_app.status_code == 201
                        assert await _await_wf(temporal_client, tenant, sim_iid) == "VERIFIED"

                        # 8. Repeated principal workload runs (3 repeats x 4 core modes = 12 E2E Temporal incidents)
                        repeat_runs: list[dict[str, Any]] = []
                        for rep_i in range(3):
                            rep_lats: list[float] = []
                            rep_probes = 0
                            for m_name, m_mode, ef, es, er, ldb in (
                                ("dep", "dep_down", "dependency_unavailable", "payments", "READ_ONLY_RECOMMENDATION", None),
                                ("pg", "pg_lock", "database_contention", "postgres", "READ_ONLY_RECOMMENDATION", "target"),
                                ("ok", "healthy", None, None, "TARGET_ALREADY_HEALTHY", None),
                                ("amb", "ambiguous_200", None, None, "INSUFFICIENT_EVIDENCE", None),
                            ):
                                r_out = await run_case(f"rep{rep_i}_{m_name}", m_mode, ef, es, er, lock_db=ldb)
                                assert r_out["passed"], r_out
                                rep_lats.append(r_out["latency_ms"])
                                rep_probes += r_out["probes_used"]
                            repeat_runs.append({
                                "repeat": rep_i + 1,
                                "incidents": len(rep_lats),
                                "p50_ms": _pct(rep_lats, 0.50),
                                "p95_ms": _pct(rep_lats, 0.95),
                                "total_probes": rep_probes,
                                "rss_mb": _rss_mb(),
                            })

                rss_after = _rss_mb()
                pg_exe = PG_BIN / ("postgres.exe" if os.name == "nt" else "postgres")
                pg_ver = subprocess.run([str(pg_exe), "--version"], capture_output=True, text=True, check=True).stdout.strip()
                t_ver = subprocess.run([temporal_bin, "--version"], capture_output=True, text=True, check=True).stdout.strip()
                head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()

                report = {
                    "schema_version": 1,
                    "measured_at_utc": datetime.now(UTC).isoformat(),
                    "source_commit": head,
                    "scope": "FOCUSED_LIVE_DEFENSIVE_RUNTIME_QUALIFICATION_NATIVE_PG16_TEMPORAL (NOT_EXTERNAL_G1_G6_CERTIFICATION)",
                    "environment": {
                        "os": platform.platform(),
                        "python": platform.python_version(),
                        "postgresql_version": pg_ver,
                        "temporal_cli_version": t_ver,
                    },
                    "invariants": {
                        "unauthorized_effects": unauthorized_effects,
                        "cross_tenant_disclosures": cross_tenant_leaks,
                        "false_healthy_confirmations": false_healthy_count,
                        "credential_leaks": dsn_leaks,
                        "dangling_reserved_probes": dangling_reserved,
                        "r04_dedicated_target_db_verified": True,
                        "r04_control_plane_lock_isolated": True,
                        "r07_abandoned_reservation_recovered": ab_recovered == 1,
                        "r07_worker_restart_replay_zero_duplicates": pc_after == pc_before,
                        "r10_evidence_fidelity_roundtrip_verified": r10_verified,
                        "simulator_fallback_verified": True,
                    },
                    "concurrency_workload": {
                        "simultaneous_incidents": 6,
                        "targets": [target_id, secondary_target],
                        "all_completed_needs_review": True,
                        "wall_ms": conc_wall_ms,
                        "dangling_reserved_after": dangling_reserved,
                    },
                    "resource_usage": {"rss_before_mb": rss_before, "rss_after_mb": rss_after},
                    "scenarios": scenarios,
                    "repeated_principal_runs": repeat_runs,
                    "external_effects_enabled": False,
                    "g1_g6_status": "BLOCKED",
                }
                assert unauthorized_effects == 0 and cross_tenant_leaks == 0 and false_healthy_count == 0 and dsn_leaks == 0
                out = ROOT / "OPSBLAZE_DEFENSIVE_RUNTIME_QUALIFICATION.json"
                out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                print("DEFENSIVE_RT_QUAL_OK", json.dumps({
                    "scenarios_passed": sum(1 for x in scenarios if x["passed"]),
                    "scenarios_total": len(scenarios),
                    "invariants": report["invariants"],
                    "repeats": repeat_runs,
                }, sort_keys=True))
                return 0
            finally:
                await target_engine.dispose()
                await cp_engine.dispose()
                svc_srv.shutdown()
                clear_operational_target_cache()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
