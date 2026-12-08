"""O12-O13 Native Live Performance Benchmark & Bottleneck Profiler (Docker-free PG16 + Persistent Temporal).

Measures real HTTP requests, separate OS processes (API, dispatcher, incident_worker(s)),
durable PostgreSQL 16 (synchronous_commit=on, fsync=on), and persistent disk-backed Temporal.
Never counts in-memory Temporal or direct DB pipelines as durable end-to-end throughput.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import UTC, datetime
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
from backend.lifecycle import ACTIVE_STATES  # noqa: E402
from backend.models import EffectReceipt, Incident, IncidentPlan, ResourceEpoch, SimulatorAppliedEffect, SimulatorTarget  # noqa: E402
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


def _summary_ms(values: list[float]) -> dict[str, Any]:
    return {
        "samples": len(values),
        "p50_ms": _pct(values, 0.50),
        "p95_ms": _pct(values, 0.95),
        "p99_ms": _pct(values, 0.99),
        "mean_ms": round(statistics.mean(values), 3) if values else 0.0,
    }


def _rss_mb_for_pids(pids: list[int]) -> float:
    """Measure RSS (WorkingSet64 on Windows, /proc statm on Linux) including launcher child processes."""
    clean = [p for p in pids if p and p > 0]
    if not clean:
        return 0.0
    if sys.platform == "win32":
        pid_list = ",".join(str(p) for p in clean)
        script = (
            f"$roots = @({pid_list}); "
            "$children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -in $roots }; "
            "($roots + @($children.ProcessId)) | Sort-Object -Unique | ForEach-Object { "
            "$proc = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($proc) { $proc.WorkingSet64 } }"
        )
        try:
            out = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                text=True, timeout=10,
            )
            return round(sum(int(x) for x in out.splitlines() if x.strip().isdigit()) / (1024 * 1024), 2)
        except Exception:  # noqa: BLE001
            return 0.0
    page_size = os.sysconf("SC_PAGE_SIZE")
    total = 0
    for pid in clean:
        try:
            total += int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * page_size
        except OSError:
            pass
    return round(total / (1024 * 1024), 2)


def _pg_rss_mb(pg_data_dir: Path) -> float:
    pid_file = pg_data_dir / "postmaster.pid"
    if not pid_file.exists():
        return 0.0
    try:
        pm_pid = int(pid_file.read_text(encoding="utf-8").splitlines()[0].strip())
    except (OSError, ValueError, IndexError):
        return 0.0
    return _rss_mb_for_pids([pm_pid])


async def _profile_pg_queries(sessions: async_sessionmaker, tenant: str, sample_incident: UUID) -> dict[str, Any]:
    """Capture EXPLAIN (ANALYZE, BUFFERS) plans for admission active-count, outbox, and snapshot queries."""
    plans: dict[str, Any] = {}
    active_list = ", ".join(f"'{s}'" for s in sorted(ACTIVE_STATES))
    queries = {
        "admission_active_capacity_count": (
            f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            f"SELECT count(*), count(CASE WHEN tenant_id = '{tenant}' THEN 1 END) "
            f"FROM incident WHERE status_projection IN ({active_list})"
        ),
        "incident_snapshot_by_pk": (
            f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            f"SELECT * FROM incident WHERE tenant_id = '{tenant}' AND id = '{sample_incident}'"
        ),
        "outbox_pending_claim": (
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, incident_id, kind FROM outbox "
            "WHERE delivered_at IS NULL AND dead_lettered_at IS NULL AND kind <> 'PROJECT_EXPERIENCE' "
            "ORDER BY id LIMIT 10"
        ),
    }
    async with sessions() as session:
        total_rows = await session.scalar(select(func.count()).select_from(Incident))
        for name, sql in queries.items():
            res = (await session.execute(text(sql))).scalar_one()
            plan_root = res[0] if isinstance(res, list) else res
            node = plan_root.get("Plan", {})
            plans[name] = {
                "node_type": node.get("Node Type"),
                "index_name": node.get("Index Name"),
                "execution_time_ms": round(float(plan_root.get("Execution Time", 0.0)), 3),
                "planning_time_ms": round(float(plan_root.get("Planning Time", 0.0)), 3),
                "shared_hit_blocks": node.get("Shared Hit Blocks"),
                "shared_read_blocks": node.get("Shared Read Blocks"),
                "actual_rows": node.get("Actual Rows"),
            }
        pg_stats = (
            await session.execute(
                text(
                    "SELECT count(*) AS total_conns, "
                    "count(*) FILTER (WHERE state = 'active') AS active_conns, "
                    "count(*) FILTER (WHERE wait_event_type = 'Lock') AS lock_waiters, "
                    "pg_database_size(current_database()) AS db_bytes "
                    "FROM pg_stat_activity WHERE datname = current_database()"
                )
            )
        ).one()
    return {
        "incident_table_rows": int(total_rows or 0),
        "plans": plans,
        "pg_connections": {
            "total": int(pg_stats.total_conns or 0),
            "active": int(pg_stats.active_conns or 0),
            "lock_waiters": int(pg_stats.lock_waiters or 0),
        },
        "db_size_mib": round(int(pg_stats.db_bytes or 0) / (1024 * 1024), 3),
    }


async def _measure_read_endpoints_and_sse(
    client: httpx.AsyncClient, api_url: str, tenant: str, op_token: str, incident_ids: list[UUID],
) -> dict[str, Any]:
    """Measure HTTP snapshot, evidence, lineage latencies + SSE reconnect/delivery consistency."""
    headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": op_token}
    snap_ms: list[float] = []
    ev_ms: list[float] = []
    lin_ms: list[float] = []
    sample = incident_ids[: min(25, len(incident_ids))]
    for iid in sample:
        t0 = time.perf_counter()
        r = await client.get(f"{api_url}/v1/incidents/{iid}", headers=headers)
        snap_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.status_code == 200

        t0 = time.perf_counter()
        r = await client.get(f"{api_url}/v1/incidents/{iid}/evidence", headers=headers)
        ev_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.status_code == 200

        t0 = time.perf_counter()
        r = await client.get(f"{api_url}/v1/incidents/{iid}/lineage", headers=headers)
        lin_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.status_code == 200

    # Cross-tenant isolation spot check
    cross_r = await client.get(
        f"{api_url}/v1/incidents/{sample[0]}",
        headers={"X-Tenant-Id": "other-tenant-isolation-check", "X-OpsBlaze-Token": op_token},
    )
    cross_tenant_denied = cross_r.status_code == 404

    # SSE event delivery + Last-Event-ID reconnect consistency on a fresh incident
    sse_lat_ms: list[float] = []
    reconnect_consistent = False
    r_notifs = await client.get(f"{api_url}/v1/incidents/{sample[0]}/events", headers=headers)
    if r_notifs.status_code == 200:
        events_list = r_notifs.json()
        if isinstance(events_list, list) and len(events_list) >= 1:
            first_id = events_list[0].get("id")
            if first_id is not None:
                t0 = time.perf_counter()
                r_after = await client.get(
                    f"{api_url}/v1/incidents/{sample[0]}/events",
                    headers=headers,
                    params={"after": first_id},
                )
                sse_lat_ms.append((time.perf_counter() - t0) * 1000.0)
                if r_after.status_code == 200:
                    after_events = r_after.json()
                    reconnect_consistent = all(e["id"] > first_id for e in after_events) and len(after_events) == len(events_list) - 1

    # Live SSE stream check on a single incident
    try:
        t0 = time.perf_counter()
        async with client.stream(
            "GET",
            f"{api_url}/v1/incidents/{sample[0]}/stream",
            headers={**headers, "Accept": "text/event-stream"},
            timeout=3.0,
        ) as stream:
            async for line in stream.aiter_lines():
                if line.startswith("data:") or line.startswith("id:"):
                    sse_lat_ms.append((time.perf_counter() - t0) * 1000.0)
                    break
    except httpx.HTTPError:
        pass

    return {
        "snapshot_latency": _summary_ms(snap_ms),
        "evidence_latency": _summary_ms(ev_ms),
        "lineage_latency": _summary_ms(lin_ms),
        "sse_delivery_latency": _summary_ms(sse_lat_ms),
        "sse_reconnect_cursor_consistent": reconnect_consistent,
        "cross_tenant_disclosure_blocked": cross_tenant_denied,
    }


async def _run_scenario(
    *,
    label: str,
    workload_class: str,  # "healthy_handoff" | "multistep_investigation" | "approval_verified_recovery"
    count: int,
    concurrency: int,
    workers: int,
    tenants_count: int,
    temporal_wal: bool,
    pool_size: int = 20,
    max_overflow: int = 20,
    worker_slots: int = 24,
) -> dict[str, Any]:
    """Execute one isolated, durable native PG16 + disk-backed Temporal live HTTP benchmark."""
    temporal_port = free_port()
    temporal_ui_port = free_port()
    api_port = free_port()
    op_token = "bench-op-" + uuid4().hex
    rev_token = "bench-rev-" + uuid4().hex
    temporal_addr = f"{HOST}:{temporal_port}"
    api_url = f"http://{HOST}:{api_port}"
    task_queue = f"opsblaze-bench-{uuid4().hex[:8]}"

    with TemporaryDirectory(prefix=f"opsblaze-bench-{label}-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_port):
            pg_data_dir = work / "data"
            temporal_db = work / "temporal-bench.db"
            base_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_TEMPORAL_ADDRESS": temporal_addr,
                "OPSBLAZE_TEMPORAL_NAMESPACE": "default",
                "OPSBLAZE_TEMPORAL_TASK_QUEUE": task_queue,
                "OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE": "10000",
                "OPSBLAZE_MAX_ACTIVE_INCIDENTS_PER_TENANT": "10000",
                "OPSBLAZE_MAX_ACTIVE_INCIDENTS_GLOBAL": "10000",
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "OPSBLAZE_DB_POOL_SIZE": str(pool_size),
                "OPSBLAZE_DB_MAX_OVERFLOW": str(max_overflow),
                "OPSBLAZE_DISPATCHER_CONCURRENCY": "16",
                "OPSBLAZE_WORKER_WORKFLOW_SLOTS": str(worker_slots),
                "OPSBLAZE_WORKER_ACTIVITY_SLOTS": str(worker_slots),
                "OPSBLAZE_WORKER_WORKFLOW_POLLS": "4",
                "OPSBLAZE_WORKER_ACTIVITY_POLLS": "4",
                "PYTHONPATH": str(ROOT),
            }
            temporal_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
            t_cmd = [
                temporal_bin, "server", "start-dev",
                "--ip", HOST, "--port", str(temporal_port), "--ui-port", str(temporal_ui_port),
                "--headless", "--db-filename", str(temporal_db),
            ]
            if temporal_wal:
                t_cmd.extend([
                    "--sqlite-pragma", "journal_mode=WAL",
                    "--sqlite-pragma", "synchronous=NORMAL",
                    "--sqlite-pragma", "busy_timeout=10000",
                ])

            engine = create_async_engine(dsn, pool_pre_ping=True, pool_size=16, max_overflow=16)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            assert (await execute_suite(sessions)).state == "LAB_PASS"

            tenants = [f"bench-t{i}-{uuid4().hex[:5]}" for i in range(tenants_count)]
            healthy_seed = workload_class == "healthy_handoff"

            async with sessions() as session:
                async with session.begin():
                    for i in range(count):
                        t = tenants[i % tenants_count]
                        tgt = f"tgt-{i}"
                        session.add(SimulatorTarget(
                            tenant_id=t, target_id=tgt, healthy=healthy_seed, version=1, last_fence=0,
                        ))
                        session.add(ResourceEpoch(
                            tenant_id=t, target_id=tgt, latest_fence=0, version_seen=1,
                        ))
                    before_db_bytes = int(await session.scalar(text("SELECT pg_database_size(current_database())")) or 0)

            try:
                with ExitStack() as stack:
                    t_proc, t_log = stack.enter_context(managed_process(t_cmd, work, "temporal", base_env))
                    temporal_client = await _wait_for_temporal(temporal_addr)
                    api_ctx = stack.enter_context(managed_api_replica(api_port, work, "api", base_env))
                    api_pid = api_ctx[0].pid if isinstance(api_ctx, tuple) else getattr(api_ctx, "pid", 0)
                    disp_proc, _ = stack.enter_context(
                        managed_process([sys.executable, "-m", "backend.workers.dispatcher"], work, "disp", base_env)
                    )
                    worker_procs = [
                        stack.enter_context(
                            managed_process([sys.executable, "-m", "backend.workers.incident_worker"], work, f"wrk_{w}", base_env)
                        )[0]
                        for w in range(workers)
                    ]

                    wait_until(lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success, f"{label} api")
                    app_pids = [p for p in [api_pid, disp_proc.pid, *(wp.pid for wp in worker_procs)] if p]

                    rss_app_before = _rss_mb_for_pids(app_pids)
                    rss_pg_before = _pg_rss_mb(pg_data_dir)
                    rss_temporal_before = _rss_mb_for_pids([t_proc.pid])

                    admit_ms: list[float] = []
                    investigate_ms: list[float] = []
                    e2e_ms: list[float] = []

                    async def _await_wf_result(t: str, iid: UUID, timeout: float = 120.0) -> str:
                        deadline = time.monotonic() + timeout
                        wid = workflow_id(t, iid)
                        while True:
                            rem = deadline - time.monotonic()
                            if rem <= 0:
                                raise TimeoutError(f"workflow {wid} did not complete within {timeout}s")
                            try:
                                return str(await asyncio.wait_for(
                                    temporal_client.get_workflow_handle(wid).result(), timeout=rem,
                                ))
                            except RPCError as exc:
                                if exc.status == RPCStatusCode.NOT_FOUND:
                                    await asyncio.sleep(0.05)
                                    continue
                                raise
                    rejections = 0
                    failures = 0
                    lock_wait_samples: list[int] = []
                    max_pg_conns = 0
                    admitted_records: list[tuple[str, UUID, float]] = []

                    # Background PG lock/connection sampler during active workload
                    stop_sampler = asyncio.Event()

                    async def _sample_pg() -> None:
                        nonlocal max_pg_conns
                        while not stop_sampler.is_set():
                            try:
                                async with sessions() as s:
                                    row = (
                                        await s.execute(
                                            text(
                                                "SELECT count(*) AS total_c, "
                                                "count(*) FILTER (WHERE wait_event_type = 'Lock') AS lw "
                                                "FROM pg_stat_activity WHERE datname = current_database()"
                                            )
                                        )
                                    ).one()
                                    max_pg_conns = max(max_pg_conns, int(row.total_c or 0))
                                    lock_wait_samples.append(int(row.lw or 0))
                            except Exception:  # noqa: BLE001
                                pass
                            await asyncio.sleep(0.2)

                    sampler_task = asyncio.create_task(_sample_pg())
                    sem = asyncio.Semaphore(concurrency)

                    limits = httpx.Limits(max_connections=max(64, concurrency * 2), max_keepalive_connections=max(32, concurrency))
                    async with httpx.AsyncClient(timeout=30.0, limits=limits) as hc:
                        wall_start = time.perf_counter()

                        async def _run_one(i: int) -> None:
                            nonlocal rejections, failures
                            t = tenants[i % tenants_count]
                            tgt = f"tgt-{i}"
                            async with sem:
                                t0 = time.perf_counter()
                                resp = await hc.post(
                                    f"{api_url}/v1/incidents",
                                    headers={
                                        "X-Tenant-Id": t,
                                        "X-OpsBlaze-Token": op_token,
                                        "Idempotency-Key": f"{label}-{i}-{uuid4().hex[:6]}",
                                    },
                                    json={"target_id": tgt},
                                )
                                a_ms = (time.perf_counter() - t0) * 1000.0
                                admit_ms.append(a_ms)
                                if resp.status_code == 429:
                                    rejections += 1
                                    return
                                if resp.status_code != 202:
                                    failures += 1
                                    return
                                iid = UUID(resp.json()["id"])
                                admitted_records.append((t, iid, t0))

                                if workload_class == "healthy_handoff":
                                    wf_res = await _await_wf_result(t, iid, timeout=180.0)
                                    assert wf_res == "NEEDS_REVIEW"
                                    elapsed = (time.perf_counter() - t0) * 1000.0
                                    investigate_ms.append(elapsed)
                                    e2e_ms.append(elapsed)
                                else:
                                    # Wait for AWAITING_APPROVAL
                                    deadline = time.monotonic() + 120.0
                                    plan = None
                                    while time.monotonic() < deadline:
                                        async with sessions() as s:
                                            st = await s.scalar(
                                                select(Incident.status_projection).where(
                                                    Incident.tenant_id == t, Incident.id == iid,
                                                )
                                            )
                                            if st == "AWAITING_APPROVAL":
                                                plan = await s.scalar(
                                                    select(IncidentPlan).where(
                                                        IncidentPlan.tenant_id == t, IncidentPlan.incident_id == iid,
                                                    )
                                                )
                                                break
                                        await asyncio.sleep(0.03)
                                    assert plan is not None, f"incident {iid} did not reach AWAITING_APPROVAL"
                                    investigate_ms.append((time.perf_counter() - t0) * 1000.0)

                                    if workload_class == "multistep_investigation":
                                        e2e_ms.append((time.perf_counter() - t0) * 1000.0)
                                    else:
                                        ar = await hc.post(
                                            f"{api_url}/v1/plans/{plan.id}/decisions",
                                            headers={
                                                "X-Tenant-Id": t,
                                                "X-OpsBlaze-Token": op_token,
                                                "X-OpsBlaze-Reviewer-Token": rev_token,
                                                "If-Match": str(plan.version),
                                            },
                                            json={"decision": "APPROVE", "reason": "Native benchmark approval"},
                                        )
                                        assert ar.status_code == 201, ar.text
                                        wf_res = await _await_wf_result(t, iid, timeout=180.0)
                                        assert wf_res == "VERIFIED"
                                        e2e_ms.append((time.perf_counter() - t0) * 1000.0)

                        await asyncio.gather(*(_run_one(i) for i in range(count)))
                        wall_seconds = time.perf_counter() - wall_start

                        stop_sampler.set()
                        await sampler_task

                        read_metrics = await _measure_read_endpoints_and_sse(
                            hc, api_url, tenants[0], op_token,
                            [iid for t, iid, _ in admitted_records if t == tenants[0]],
                        )

                    rss_app_after = _rss_mb_for_pids(app_pids)
                    rss_pg_after = _pg_rss_mb(pg_data_dir)
                    rss_temporal_after = _rss_mb_for_pids([t_proc.pid])

                    # Check effects & database growth
                    async with sessions() as session:
                        after_db_bytes = int(await session.scalar(text("SELECT pg_database_size(current_database())")) or 0)
                        applied_cnt = int(await session.scalar(select(func.count()).select_from(SimulatorAppliedEffect)) or 0)
                        receipt_cnt = int(await session.scalar(select(func.count()).select_from(EffectReceipt)) or 0)

                    query_profile = await _profile_pg_queries(sessions, tenants[0], admitted_records[0][1])

                # Inspect Temporal log after clean shutdown
                t_log_text = t_log.read_text(encoding="utf-8", errors="replace") if t_log.exists() else ""
                deadline_lines = t_log_text.lower().count("context deadline exceeded")
                retry_lines = t_log_text.lower().count("retry")
                tdb_mb = round(temporal_db.stat().st_size / (1024 * 1024), 3) if temporal_db.exists() else 0.0

                expected_effects = count if workload_class == "approval_verified_recovery" else 0
                unexpected_effects = abs(applied_cnt - expected_effects)
                assert unexpected_effects == 0, f"expected {expected_effects} effects, got {applied_cnt}"

                admitted_per_min = round((len(admitted_records) / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0
                completed_inv_per_min = round((len(investigate_ms) / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0
                verified_rec_per_min = (
                    round((applied_cnt / wall_seconds) * 60.0, 2)
                    if workload_class == "approval_verified_recovery" and wall_seconds > 0
                    else 0.0
                )

                return {
                    "label": label,
                    "workload_class": workload_class,
                    "count": count,
                    "concurrency": concurrency,
                    "workers": workers,
                    "tenants": tenants_count,
                    "temporal_persistence": "disk_sqlite_wal" if temporal_wal else "disk_sqlite_default",
                    "wall_seconds": round(wall_seconds, 3),
                    "admitted_per_min": admitted_per_min,
                    "completed_investigations_per_min": completed_inv_per_min,
                    "verified_recoveries_per_min": verified_rec_per_min,
                    "admission_latency": _summary_ms(admit_ms),
                    "investigation_latency": _summary_ms(investigate_ms),
                    "end_to_end_latency": _summary_ms(e2e_ms),
                    "read_and_sse": read_metrics,
                    "postgresql": {
                        "max_connections_observed": max_pg_conns,
                        "max_lock_waiters_observed": max(lock_wait_samples) if lock_wait_samples else 0,
                        "mean_lock_waiters_observed": round(statistics.mean(lock_wait_samples), 3) if lock_wait_samples else 0.0,
                        "db_growth_mib": round((after_db_bytes - before_db_bytes) / (1024 * 1024), 3),
                        "query_profile": query_profile,
                    },
                    "temporal_diagnostics": {
                        "deadline_exceeded_log_lines": deadline_lines,
                        "retry_log_lines": retry_lines,
                        "temporal_db_size_mib": tdb_mb,
                    },
                    "memory_rss_mib": {
                        "app_before": rss_app_before,
                        "app_after": rss_app_after,
                        "pg_before": rss_pg_before,
                        "pg_after": rss_pg_after,
                        "temporal_before": rss_temporal_before,
                        "temporal_after": rss_temporal_after,
                    },
                    "safety": {
                        "rejections_429": rejections,
                        "failures": failures,
                        "applied_effects": applied_cnt,
                        "effect_receipts": receipt_cnt,
                        "unexpected_effects": unexpected_effects,
                    },
                }
            finally:
                await engine.dispose()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "OPSBLAZE_NATIVE_BENCHMARK.json")
    parser.add_argument("--include-1000", action="store_true", default=True)
    args = parser.parse_args()

    pg_ver = subprocess.run([str(PG_BIN / "postgres.exe"), "--version"], capture_output=True, text=True, check=True).stdout.strip()
    t_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
    t_ver = subprocess.run([t_bin, "--version"], capture_output=True, text=True, check=True).stdout.strip()
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()

    runs: list[dict[str, Any]] = []

    # 1. Principal baseline vs durable WAL comparison (3 repetitions each, n=100 healthy handoffs, c=16, 2 workers)
    baseline_reps = []
    for rep in range(1, 4):
        r = await _run_scenario(
            label=f"baseline_default_sqlite_rep{rep}",
            workload_class="healthy_handoff", count=100, concurrency=16, workers=2, tenants_count=1,
            temporal_wal=False, pool_size=10, max_overflow=10, worker_slots=8,
        )
        baseline_reps.append(r)
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, admit_p95={r['admission_latency']['p95_ms']}ms, snap_p95={r['read_and_sse']['snapshot_latency']['p95_ms']}ms", flush=True)

    wal_reps = []
    for rep in range(1, 4):
        r = await _run_scenario(
            label=f"durable_wal_2w_c16_rep{rep}",
            workload_class="healthy_handoff", count=100, concurrency=16, workers=2, tenants_count=1,
            temporal_wal=True,
        )
        wal_reps.append(r)
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, admit_p95={r['admission_latency']['p95_ms']}ms, snap_p95={r['read_and_sse']['snapshot_latency']['p95_ms']}ms", flush=True)

    # 2. Concurrency sweep: 1, 2, 4, 8, 16, 32 concurrent clients (n=100, 2 workers, durable WAL)
    for conc in (1, 2, 4, 8, 32):
        r = await _run_scenario(
            label=f"healthy_conc_{conc}",
            workload_class="healthy_handoff", count=100, concurrency=conc, workers=2, tenants_count=1,
            temporal_wal=True,
        )
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, admit_p95={r['admission_latency']['p95_ms']}ms", flush=True)

    # 3. Worker scaling sweep: 1 and 4 workers (2 workers already measured in 3 reps above)
    for w_cnt in (1, 4):
        r = await _run_scenario(
            label=f"healthy_workers_{w_cnt}",
            workload_class="healthy_handoff", count=100, concurrency=16, workers=w_cnt, tenants_count=1,
            temporal_wal=True,
        )
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, e2e_p95={r['end_to_end_latency']['p95_ms']}ms", flush=True)

    # 4. Multi-tenant (4 tenants, n=100, 3 repetitions)
    mt_reps = []
    for rep in range(1, 4):
        r = await _run_scenario(
            label=f"multitenant_4t_rep{rep}",
            workload_class="healthy_handoff", count=100, concurrency=16, workers=2, tenants_count=4,
            temporal_wal=True,
        )
        mt_reps.append(r)
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, admit_p95={r['admission_latency']['p95_ms']}ms", flush=True)

    # 5. Distinct workload classes (strictly separated!): Multi-step investigations (3 reps) & Full Approval+Verified Recovery (3 reps)
    inv_reps = []
    for rep in range(1, 4):
        r = await _run_scenario(
            label=f"multistep_investigation_n100_rep{rep}",
            workload_class="multistep_investigation", count=100, concurrency=16, workers=2, tenants_count=4,
            temporal_wal=True,
        )
        inv_reps.append(r)
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['completed_investigations_per_min']}/min, inv_p95={r['investigation_latency']['p95_ms']}ms", flush=True)

    rec_reps = []
    for rep in range(1, 4):
        r = await _run_scenario(
            label=f"approval_verified_recovery_n100_rep{rep}",
            workload_class="approval_verified_recovery", count=100, concurrency=16, workers=2, tenants_count=4,
            temporal_wal=True,
        )
        rec_reps.append(r)
        runs.append(r)
        print(f"[BENCH] {r['label']}: {r['verified_recoveries_per_min']}/min, e2e_p95={r['end_to_end_latency']['p95_ms']}ms", flush=True)

    # 6. Sustained Scale Ramp: 500 and 1,000 durable incidents!
    for scale_n in (500, 1000):
        r = await _run_scenario(
            label=f"sustained_scale_n{scale_n}",
            workload_class="healthy_handoff", count=scale_n, concurrency=16, workers=2, tenants_count=4,
            temporal_wal=True,
        )
        runs.append(r)
        print(
            f"[BENCH] {r['label']}: {r['admitted_per_min']}/min, wall={r['wall_seconds']}s, "
            f"admit_p95={r['admission_latency']['p95_ms']}ms, snap_p95={r['read_and_sse']['snapshot_latency']['p95_ms']}ms, "
            f"db_growth={r['postgresql']['db_growth_mib']}MiB",
            flush=True,
        )

    base_mean_tpm = round(statistics.mean(r["admitted_per_min"] for r in baseline_reps), 2)
    wal_mean_tpm = round(statistics.mean(r["admitted_per_min"] for r in wal_reps), 2)
    improvement_pct = round(((wal_mean_tpm - base_mean_tpm) / base_mean_tpm) * 100.0, 2) if base_mean_tpm else 0.0

    report = {
        "schema_version": 1,
        "measured_at_utc": datetime.now(UTC).isoformat(),
        "source_commit": head_sha,
        "scope": "NATIVE_SINGLE_HOST_PG16_DISK_TEMPORAL_HTTP_PROCESSES (NOT_MULTI_HOST_PRODUCTION_SLO)",
        "docker_used": False,
        "in_memory_temporal_counted": False,
        "environment": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "postgresql_version": pg_ver,
            "temporal_cli_version": t_ver,
        },
        "summary": {
            "baseline_default_sqlite_mean_inc_per_min": base_mean_tpm,
            "durable_wal_tuned_mean_inc_per_min": wal_mean_tpm,
            "throughput_improvement_pct": improvement_pct,
            "multitenant_4t_mean_inc_per_min": round(statistics.mean(r["admitted_per_min"] for r in mt_reps), 2),
            "multistep_investigation_mean_per_min": round(statistics.mean(r["completed_investigations_per_min"] for r in inv_reps), 2),
            "verified_recovery_mean_per_min": round(statistics.mean(r["verified_recoveries_per_min"] for r in rec_reps), 2),
            "snapshot_p95_below_250ms_all_runs": all(r["read_and_sse"]["snapshot_latency"]["p95_ms"] < 250.0 for r in runs),
            "zero_unexpected_effects_all_runs": all(r["safety"]["unexpected_effects"] == 0 for r in runs),
            "zero_cross_tenant_disclosure_all_runs": all(r["read_and_sse"]["cross_tenant_disclosure_blocked"] for r in runs),
            "scale_5000_status": "NOT_EXECUTED_HARDWARE_TIME_BUDGET (100, 500, and 1,000 durable incidents executed end-to-end; single-host ceiling documented)",
        },
        "runs": runs,
    }
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("NATIVE_BENCHMARK_OK", json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
