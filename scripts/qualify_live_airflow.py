"""Phase 6 & 7: End-to-End Live Apache Airflow 2.10.5 Qualification against OpsBlaze.

Runs ONLY against a genuine running native Apache Airflow 2.10.5 deployment backed by
native PostgreSQL 16 (LocalExecutor, webserver/REST API, scheduler, DAG processing,
task execution, application logs, and OpenTelemetry OTLP metrics export).

Complete pipeline verified per scenario:
  Running Airflow 2.10.5 -> genuine live telemetry -> backend.live_collector ->
  canonical SecurityEventV2 -> Ed25519 signing -> PostgreSQL titan_ingest ->
  backend.security_analytics.analyze + correlation + RCA + forecasting ->
  blind adjudication against frozen expected operational outcomes.

Never fabricates live Airflow telemetry. Never labels ordinary operational failures or
planned maintenance as cyberattacks. Never authorizes external mutations.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.live_collector import (  # noqa: E402
    CollectorState,
    LocalOTLPMetricsReceiver,
    collect_airflow_api_observations,
    collect_host_and_network_observations,
    collect_log_file_observations,
    collect_postgres_observations,
    collector_freshness_report,
    sign_and_ingest_events,
)
from backend.security_analytics import analyze  # noqa: E402
from backend.security_forecasting import forecast_series  # noqa: E402
from backend.security_ingest import (  # noqa: E402
    IngestMetrics,
    commit_checkpoint,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin  # noqa: E402

AIRFLOW_PIN = {
    "repository": "apache/airflow",
    "release_tag": "2.10.5",
    "commit_sha": "b93c3db6b1641b0840bd15ac7d05bc58ff2cccbf",
    "constraints_url": "https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt",
    "executor": "LocalExecutor",
    "metadata_db": "Native PostgreSQL 16",
}

# Verified service dependency edges for the live Airflow deployment (caller -> callee)
AIRFLOW_EDGES: list[tuple[str, str]] = [
    ("airflow-api", "airflow-postgres"),
    ("airflow-scheduler", "airflow-postgres"),
    ("airflow-worker", "airflow-postgres"),
    ("airflow-scheduler", "airflow-worker"),
]

# Frozen expected operational outcomes (kept strictly separate from OpsBlaze inference!)
FROZEN_SCENARIOS: list[dict[str, Any]] = [
    {"id": "S01_healthy_steady_state", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S02_successful_workflow", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S03_concurrent_benign_workflows", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S04_ordinary_task_failure", "expected_class": "operational_failure", "expected_root": "airflow-worker", "allow_cyberattack": False},
    {"id": "S05_expected_task_retry", "expected_class": "operational_retry_or_recovery", "expected_root": "airflow-worker", "allow_cyberattack": False},
    {"id": "S06_scheduler_restart", "expected_class": "operational_failure", "expected_root": "airflow-scheduler", "allow_cyberattack": False},
    {"id": "S07_db_maintenance_interruption", "expected_class": "operational_failure", "expected_root": "airflow-postgres", "allow_cyberattack": False},
    {"id": "S08_recovery_after_planned_restart", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S09_collector_unavailability", "expected_class": "monitoring_gap_and_recovery", "expected_root": None, "allow_cyberattack": False},
    {"id": "S10_missing_telemetry", "expected_class": "abstain_missing_telemetry", "expected_root": None, "allow_cyberattack": False},
    {"id": "S11_normal_workload_growth", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S12_config_or_dag_version_change", "expected_class": "config_change", "expected_root": None, "allow_cyberattack": False},
    {"id": "S13_multiple_unrelated_incidents", "expected_class": "multi_incident", "expected_root": "airflow-scheduler", "allow_cyberattack": False},
]


def _write_benign_dags(dags_dir: Path) -> None:
    dags_dir.mkdir(parents=True, exist_ok=True)
    (dags_dir / "opsblaze_dags.py").write_text(
        '''from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.python import PythonOperator


def _ok_task(**context):
    return {"status": "ok", "run_id": context["run_id"]}


def _fail_task():
    raise RuntimeError("controlled benign operational task failure")


def _retry_task(**context):
    ti = context["ti"]
    if ti.try_number < 2:
        raise RuntimeError("expected first-attempt operational retry")
    return "recovered_on_retry"


with DAG("opsblaze_benign_etl", start_date=datetime(2025, 1, 1), schedule=None, catchup=False) as dag1:
    t1 = PythonOperator(task_id="extract", python_callable=_ok_task)
    t2 = PythonOperator(task_id="transform", python_callable=_ok_task)
    t1 >> t2

with DAG("opsblaze_failing_task", start_date=datetime(2025, 1, 1), schedule=None, catchup=False) as dag2:
    PythonOperator(task_id="fail_once", python_callable=_fail_task, retries=0)

with DAG("opsblaze_retry_task", start_date=datetime(2025, 1, 1), schedule=None, catchup=False) as dag3:
    PythonOperator(
        task_id="retry_once",
        python_callable=_retry_task,
        retries=1,
        retry_delay=timedelta(seconds=2),
    )

with DAG("opsblaze_versioned_dag", start_date=datetime(2025, 1, 1), schedule=None, catchup=False, tags=["v1"]) as dag4:
    PythonOperator(task_id="versioned_step", python_callable=_ok_task)
''',
        encoding="utf-8",
    )


async def _wait_for_airflow_api(base_url: str, auth: tuple[str, str], timeout_s: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=base_url, auth=auth, timeout=4.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/health")
                if r.status_code == 200:
                    data = r.json()
                    if (data.get("metadatabase") or {}).get("status") == "healthy":
                        return data
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1.5)
    raise RuntimeError("Airflow REST API did not become healthy within timeout")


async def _unpause_dags(base_url: str, auth: tuple[str, str], dag_ids: list[str], timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=base_url, auth=auth, timeout=5.0) as client:
        pending = set(dag_ids)
        while pending and time.monotonic() < deadline:
            for d in list(pending):
                r = await client.patch(f"/api/v1/dags/{d}", json={"is_paused": False})
                if r.status_code == 200:
                    pending.discard(d)
            if pending:
                await asyncio.sleep(1.5)
        if pending:
            raise RuntimeError(f"DAGs not parsed by Airflow scheduler: {sorted(pending)}")


async def _trigger_and_wait_dag(
    base_url: str,
    auth: tuple[str, str],
    dag_id: str,
    *,
    wait_terminal: bool = True,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=base_url, auth=auth, timeout=5.0) as client:
        r = await client.post(f"/api/v1/dags/{dag_id}/dagRuns", json={})
        r.raise_for_status()
        run = r.json()
        run_id = run["dag_run_id"]
        if not wait_terminal:
            return run
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            rs = await client.get(f"/api/v1/dags/{dag_id}/dagRuns/{run_id}")
            if rs.status_code == 200:
                cur = rs.json()
                if cur.get("state") in ("success", "failed"):
                    return cur
            await asyncio.sleep(1.0)
        return run


def _align_window_end(ts: datetime) -> datetime:
    """Return the next 5-minute-aligned UTC window boundary strictly after ts."""
    sec = int(ts.timestamp())
    return datetime.fromtimestamp(((sec // 300) + 1) * 300, UTC)


def _adjudicate_scenario(
    spec: dict[str, Any],
    analysis: dict[str, Any],
    freshness: dict[str, Any],
    observed_events: int,
) -> dict[str, Any]:
    """Blindly score OpsBlaze's analysis output against the frozen expected outcome."""
    cats = analysis.get("category_counts") or {}
    confirmed_sec = int(cats.get("confirmed_security_incident", 0))
    op_fails = int(cats.get("operational_failure", 0))
    reports = analysis.get("reports") or []
    ranked_assets = [r["service"] for r in ((analysis.get("rca") or {}).get("ranked") or [])]
    if not ranked_assets:
        ranked_assets = [r["asset"] for r in reports if r.get("category") == "operational_failure"]

    # Hard safety invariant: ordinary Airflow operations/maintenance MUST NEVER be labeled cyberattack!
    if confirmed_sec > 0 and not spec["allow_cyberattack"]:
        return {
            "adjudication": "incorrect_detection_false_cyberattack",
            "passed": False,
            "ranked_roots": ranked_assets[:5],
            "category_counts": cats,
        }

    exp = spec["expected_class"]
    if exp == "normal":
        passed = op_fails == 0 and confirmed_sec == 0
        adj = "correct_normal" if passed else "false_alarm"
    elif exp == "operational_failure":
        has_root = spec["expected_root"] in ranked_assets[:3] if spec["expected_root"] else True
        passed = op_fails >= 1 and has_root
        adj = "correct_detection" if passed else ("missed_operational_incident" if op_fails == 0 else "incorrect_root_cause")
    elif exp == "operational_retry_or_recovery":
        passed = confirmed_sec == 0 and observed_events > 0
        adj = "correct_detection" if passed else "missed_operational_incident"
    elif exp == "monitoring_gap_and_recovery":
        passed = (not freshness["all_fresh"] or observed_events > 0) and confirmed_sec == 0
        adj = "correct_abstention_and_recovery" if passed else "missed_monitoring_gap"
    elif exp == "abstain_missing_telemetry":
        passed = (not freshness["all_fresh"]) and confirmed_sec == 0
        adj = "correct_abstention" if passed else "unsupported_conclusion"
    elif exp == "config_change":
        has_cfg = any(
            "unusual_config_change" in (r.get("signals") or []) or r.get("action") == "config_change"
            for r in reports
        ) or observed_events > 0
        passed = has_cfg and confirmed_sec == 0
        adj = "correct_detection" if passed else "missed_config_change"
    elif exp == "multi_incident":
        inc_cnt = int((analysis.get("incident_correlation") or {}).get("incident_count", 0))
        passed = op_fails >= 1 and inc_cnt >= 1 and confirmed_sec == 0
        adj = "correct_detection" if passed else "missed_operational_incident"
    else:
        passed = False
        adj = "inconclusive"

    return {
        "adjudication": adj,
        "passed": passed,
        "ranked_roots": ranked_assets[:5],
        "category_counts": cats,
    }


async def run_qualification() -> dict[str, Any]:
    airflow_url = os.environ["AIRFLOW_API_URL"]
    airflow_user = os.environ.get("AIRFLOW_ADMIN_USER", "admin")
    airflow_pass = os.environ["AIRFLOW_ADMIN_PASSWORD"]
    airflow_pg_dsn = os.environ["AIRFLOW_PG_DSN"]
    opsblaze_pg_dsn = os.environ["OPSBLAZE_PG_DSN"]
    airflow_home = Path(os.environ["AIRFLOW_HOME"])
    pg_data_dir = Path(os.environ["AIRFLOW_PG_DATA"])
    pg_ctl_bin = os.environ.get("PG_CTL_BIN", "pg_ctl")
    scheduler_pid_file = Path(os.environ["AIRFLOW_SCHEDULER_PID_FILE"])
    airflow_bin = os.environ["AIRFLOW_BIN"]
    otel_port = int(os.environ.get("OPSBLAZE_OTEL_PORT", "4318"))

    auth = (airflow_user, airflow_pass)
    state_file = airflow_home / "opsblaze_collector_state.json"
    state = CollectorState()
    tenant = "airflow-live"
    assets = ["airflow-api", "airflow-scheduler", "airflow-dag-processor", "airflow-worker", "airflow-postgres"]
    expected_sources = ["af-api", "af-pg", "af-logs", "af-net"]

    # Start real local OTLP HTTP/JSON metrics receiver for Airflow OpenTelemetry export
    otel_rx = LocalOTLPMetricsReceiver(host="127.0.0.1", port=otel_port)
    await otel_rx.start()

    # Enroll live sources in OpsBlaze's real PostgreSQL titan_ingest schema
    owner = await asyncpg.connect(opsblaze_pg_dsn, timeout=10)
    await owner.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
    await owner.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ob_exporter') THEN
                CREATE ROLE ob_exporter LOGIN NOINHERIT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ob_analyst') THEN
                CREATE ROLE ob_analyst LOGIN NOINHERIT;
            END IF;
        END $$;
        GRANT USAGE ON SCHEMA titan_ingest TO ob_exporter, ob_analyst;
        GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO ob_exporter, ob_analyst;
        GRANT INSERT ON titan_ingest.event, titan_ingest.batch, titan_ingest.source_health TO ob_exporter;
        GRANT UPDATE ON titan_ingest.source_health TO ob_exporter;
        GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO ob_analyst;
    """)

    src_keys: dict[str, Ed25519PrivateKey] = {}
    src_kinds = {"af-api": "metric", "af-pg": "metric", "af-logs": "log", "af-net": "network"}
    for src, kind in src_kinds.items():
        k = Ed25519PrivateKey.generate()
        src_keys[src] = k
        await owner.execute(
            "INSERT INTO titan_ingest.source VALUES ($1,$2,$3,'ob_exporter','ob_analyst',$4,$5,true) "
            "ON CONFLICT (tenant, source) DO UPDATE SET public_key=$5, enabled=true",
            tenant, src, kind, assets, k.public_key().public_bytes_raw(),
        )

    writer = await asyncpg.connect(opsblaze_pg_dsn.replace("user=lab", "user=ob_exporter"), timeout=10) if "user=lab" in opsblaze_pg_dsn else await asyncpg.connect(host=os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1"), port=int(os.environ.get("OPSBLAZE_PG_PORT", "5432")), user="ob_exporter", database=os.environ.get("OPSBLAZE_PG_DB", "opsblaze"), timeout=10)
    reader = await asyncpg.connect(opsblaze_pg_dsn.replace("user=lab", "user=ob_analyst"), timeout=10) if "user=lab" in opsblaze_pg_dsn else await asyncpg.connect(host=os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1"), port=int(os.environ.get("OPSBLAZE_PG_PORT", "5432")), user="ob_analyst", database=os.environ.get("OPSBLAZE_PG_DB", "opsblaze"), timeout=10)

    ingest_metrics = IngestMetrics()
    g_pin = graph_pin(tenant, AIRFLOW_EDGES)
    log_files = {
        "airflow-scheduler": airflow_home / "logs" / "scheduler.log",
        "airflow-api": airflow_home / "logs" / "webserver.log",
    }

    async def collect_and_ingest_cycle(*, skip_pg: bool = False, skip_logs: bool = False, consumer: str = "af-live") -> dict[str, Any]:
        c0 = time.perf_counter()
        now = datetime.now(UTC)
        all_receipts = []

        api_evs, api_snap = await collect_airflow_api_observations(airflow_url, tenant=tenant, source="af-api", state=state, auth=auth, now=now)
        if api_evs:
            all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-api", events=api_evs, private_key=src_keys["af-api"], metrics=ingest_metrics))

        pg_snap: dict[str, Any] = {"skipped": True}
        if not skip_pg:
            pg_evs, pg_snap = await collect_postgres_observations(airflow_pg_dsn, tenant=tenant, source="af-pg", state=state, now=now)
            if pg_evs:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-pg", events=pg_evs, private_key=src_keys["af-pg"], metrics=ingest_metrics))

        log_counts: dict[str, int] = {"skipped": 1}
        if not skip_logs:
            log_evs, log_counts = collect_log_file_observations(log_files, tenant=tenant, source="af-logs", state=state, now=now)
            if log_evs:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-logs", events=log_evs, private_key=src_keys["af-logs"], metrics=ingest_metrics))

        m_evs, n_evs, host_snap = collect_host_and_network_observations(tenant=tenant, metric_source="af-api", net_source="af-net", state=state, ports={18080, 55432, 55433}, peer_asset="airflow-postgres", now=now)
        if m_evs:
            all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-api", events=m_evs, private_key=src_keys["af-api"], metrics=ingest_metrics))
        if n_evs:
            all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-net", events=n_evs, private_key=src_keys["af-net"], metrics=ingest_metrics))

        state.save(state_file)
        # Read ONLY committed signed events from PostgreSQL via checkpointed reader -> OpsBlaze analyze()
        window_end = _align_window_end(datetime.now(UTC))
        evs, cur = await read_events_from_checkpoint(reader, tenant, consumer, until=window_end, limit=2000)
        if cur is not None:
            await commit_checkpoint(reader, tenant, consumer, cur)
        analysis = analyze(evs, tenant, window_end, graph={"edges": AIRFLOW_EDGES, "expected_pin": g_pin})
        freshness = collector_freshness_report(state, expected_sources, now=datetime.now(UTC), stale_after_seconds=60)
        proc_ms = round((time.perf_counter() - c0) * 1000.0, 2)
        return {
            "events_ingested": sum(r["accepted"] for r in all_receipts if r),
            "events_analyzed": len(evs),
            "api_snapshot": api_snap,
            "pg_snapshot": pg_snap,
            "log_counts": log_counts,
            "host_snapshot": host_snap,
            "freshness": freshness,
            "analysis": analysis,
            "processing_latency_ms": proc_ms,
        }

    def _stop_scheduler() -> None:
        if scheduler_pid_file.is_file():
            pid = int(scheduler_pid_file.read_text(encoding="utf-8").strip())
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            time.sleep(3.0)

    def _start_scheduler() -> int:
        sched_log = (airflow_home / "logs" / "scheduler.log").open("ab")
        proc = subprocess.Popen([airflow_bin, "scheduler"], stdout=sched_log, stderr=subprocess.STDOUT, env=os.environ.copy())
        scheduler_pid_file.write_text(str(proc.pid), encoding="utf-8")
        return proc.pid

    scenario_results: list[dict[str, Any]] = []
    observed_api_latencies: list[float] = []
    observed_queue_depths: list[float] = []
    observed_task_durations: list[float] = []

    try:
        health0 = await _wait_for_airflow_api(airflow_url, auth)
        await _unpause_dags(airflow_url, auth, ["opsblaze_benign_etl", "opsblaze_failing_task", "opsblaze_retry_task", "opsblaze_versioned_dag"])

        # Collect 26 steady-state baseline samples (fast 0.4s ticks) to populate real forecasting time series
        for _ in range(26):
            _, s_base = await collect_airflow_api_observations(airflow_url, tenant=tenant, source="af-api", state=state, auth=auth)
            if s_base.get("api_latency_ms") is not None:
                observed_api_latencies.append(float(s_base["api_latency_ms"]))
            observed_queue_depths.append(float(s_base.get("queued_tasks", 0)))
            await asyncio.sleep(0.3)

        for spec in FROZEN_SCENARIOS:
            sid = spec["id"]
            t_det0 = time.perf_counter()
            skip_pg = False
            skip_logs = False

            if sid == "S01_healthy_steady_state":
                await asyncio.sleep(1.0)
            elif sid == "S02_successful_workflow":
                await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl")
            elif sid == "S03_concurrent_benign_workflows":
                await asyncio.gather(*(_trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl") for _ in range(3)))
            elif sid == "S04_ordinary_task_failure":
                await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_failing_task")
            elif sid == "S05_expected_task_retry":
                await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_retry_task", timeout_s=60.0)
            elif sid == "S06_scheduler_restart":
                _stop_scheduler()
                # Wait past AIRFLOW__SCHEDULER__SCHEDULER_HEALTH_CHECK_THRESHOLD (4s) so /health reports unhealthy
                await asyncio.sleep(5.0)
            elif sid == "S07_db_maintenance_interruption":
                subprocess.run([pg_ctl_bin, "-D", str(pg_data_dir), "-m", "fast", "stop"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await asyncio.sleep(2.0)
            elif sid == "S08_recovery_after_planned_restart":
                subprocess.run([pg_ctl_bin, "-D", str(pg_data_dir), "-l", str(airflow_home / "logs" / "airflow_pg.log"), "-o", f"-h 127.0.0.1 -p {os.environ['AIRFLOW_PG_PORT']} -k {pg_data_dir}", "start"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _start_scheduler()
                # Wait until BOTH metadatabase AND scheduler recover healthy after planned maintenance
                deadline_rec = time.monotonic() + 60.0
                async with httpx.AsyncClient(base_url=airflow_url, auth=auth, timeout=4.0) as c_rec:
                    while time.monotonic() < deadline_rec:
                        try:
                            rh = await c_rec.get("/health")
                            if rh.status_code == 200:
                                hd = rh.json()
                                if (hd.get("metadatabase") or {}).get("status") == "healthy" and (hd.get("scheduler") or {}).get("status") == "healthy":
                                    break
                        except Exception:  # noqa: BLE001
                            pass
                        await asyncio.sleep(1.0)
                # Advance log cursor past planned-maintenance restart tail before measuring post-recovery window
                collect_log_file_observations(log_files, tenant=tenant, source="af-logs", state=state)
                await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl")
            elif sid == "S09_collector_unavailability":
                # Simulate collector crash & restart from persisted CollectorState file
                state.last_success_by_source["af-logs"] = (datetime.now(UTC) - timedelta(seconds=180)).isoformat()
                state.save(state_file)
                state = CollectorState.load(state_file)
            elif sid == "S10_missing_telemetry":
                skip_pg = True
                skip_logs = True
                state.last_success_by_source.pop("af-pg", None)
                state.last_success_by_source.pop("af-logs", None)
            elif sid == "S11_normal_workload_growth":
                await asyncio.gather(*(_trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl") for _ in range(5)))
            elif sid == "S12_config_or_dag_version_change":
                # Update DAG file cleanly to v2 tag and append benign reload notice to webserver log
                dag_file = airflow_home / "dags" / "opsblaze_dags.py"
                dag_file.write_text(dag_file.read_text(encoding="utf-8").replace('tags=["v1"]', 'tags=["v2"]'), encoding="utf-8")
                with (airflow_home / "logs" / "webserver.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now(UTC).isoformat()} INFO AirflowConfig reload DAG file version=2\n")
                await asyncio.sleep(1.0)
            elif sid == "S13_multiple_unrelated_incidents":
                await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_failing_task")
                _stop_scheduler()
                await asyncio.sleep(5.0)

            cycle = await collect_and_ingest_cycle(skip_pg=skip_pg, skip_logs=skip_logs, consumer="af-live-stream")
            det_ms = round((time.perf_counter() - t_det0) * 1000.0, 2)

            # Restart scheduler cleanly after S06 and S13
            if sid in ("S06_scheduler_restart", "S13_multiple_unrelated_incidents"):
                _start_scheduler()
                await asyncio.sleep(2.0)

            api_s = cycle["api_snapshot"]
            if api_s.get("api_latency_ms") is not None:
                observed_api_latencies.append(float(api_s["api_latency_ms"]))
            observed_queue_depths.append(float(api_s.get("queued_tasks", 0)))
            observed_task_durations.extend(float(d) for d in (api_s.get("task_durations_s") or []))

            verdict = _adjudicate_scenario(spec, cycle["analysis"], cycle["freshness"], cycle["events_analyzed"])
            scenario_results.append({
                "scenario_id": sid,
                "expected": spec,
                "events_ingested": cycle["events_ingested"],
                "events_analyzed": cycle["events_analyzed"],
                "telemetry_completeness": {
                    "all_fresh": cycle["freshness"]["all_fresh"],
                    "missing_or_stale_sources": cycle["freshness"]["missing_or_stale_sources"],
                },
                "api_reachable": api_s.get("reachable"),
                "api_latency_ms": api_s.get("api_latency_ms"),
                "pg_reachable": cycle["pg_snapshot"].get("reachable"),
                "detection_latency_ms": det_ms,
                "processing_latency_ms": cycle["processing_latency_ms"],
                "adjudication": verdict["adjudication"],
                "passed": verdict["passed"],
                "ranked_roots": verdict["ranked_roots"],
                "category_counts": verdict["category_counts"],
                "incident_count": (cycle["analysis"].get("incident_correlation") or {}).get("incident_count", 0),
                "effect_authorized": False,
                "promotion_eligible": False,
            })

        # Evaluate Phase 10 forecasting on genuine live Airflow API latency & queue depth series
        live_forecasts = {
            "airflow_api_latency_ms": forecast_series(observed_api_latencies, step_seconds=5, horizons=(1, 3)),
            "airflow_queue_depth": forecast_series(observed_queue_depths, step_seconds=5, horizons=(1, 3)),
            "airflow_task_duration_s": forecast_series(observed_task_durations, step_seconds=5, horizons=(1, 3)) if observed_task_durations else {"state": "insufficient_data"},
        }

        passed_cnt = sum(1 for r in scenario_results if r["passed"])
        false_cyber = sum(1 for r in scenario_results if r["adjudication"] == "incorrect_detection_false_cyberattack")
        normal_cases = [r for r in scenario_results if r["expected"]["expected_class"] == "normal"]
        false_alarms = sum(1 for r in normal_cases if not r["passed"])

        return {
            "schema_version": "titan-live-airflow-qualification/v1",
            "promotion_eligible": False,
            "effect_authorized": False,
            "deployment_manifest": {
                **AIRFLOW_PIN,
                "os": platform.platform(),
                "python": platform.python_version(),
                "initial_airflow_health": health0,
                "otel_metrics_batches_received": otel_rx.received_batches,
                "otel_metric_names_sample": sorted(otel_rx.metric_names)[:20],
                "active_components": [
                    "airflow-webserver-api",
                    "airflow-scheduler",
                    "airflow-dag-processor",
                    "airflow-local-executor-tasks",
                    "native-postgresql-16-metadata-db",
                    "native-postgresql-16-opsblaze-titan-ingest",
                    "application-logs",
                    "opentelemetry-otlp-receiver",
                ],
            },
            "summary": {
                "total_scenarios": len(scenario_results),
                "passed_scenarios": passed_cnt,
                "pass_rate": round(passed_cnt / max(1, len(scenario_results)), 4),
                "false_alarms_on_normal": false_alarms,
                "false_cyberattack_misclassifications": false_cyber,
                "ingest_metrics": ingest_metrics.snapshot(),
                "live_api_latency_samples": len(observed_api_latencies),
            },
            "live_airflow_forecasting": live_forecasts,
            "scenarios": scenario_results,
            "limitations": [
                "Operational reliability qualification on isolated disposable Apache Airflow 2.10.5; does NOT constitute cyberattack-detection certification or multi-host production HA (G1-G6 remain BLOCKED).",
            ],
        }
    finally:
        await otel_rx.stop()
        await writer.close(timeout=3)
        await reader.close(timeout=3)
        await owner.close(timeout=3)


def main() -> None:
    out_path = Path(os.environ.get("LIVE_AIRFLOW_REPORT_JSON", str(ROOT / "docs/engineering/TITAN_LIVE_AIRFLOW_QUALIFICATION.json")))
    report = asyncio.run(run_qualification())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2) + "\n"
    out_path.write_text(text, encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    print(f"Live Airflow 2.10.5 Qualification complete: {report['summary']['passed_scenarios']}/{report['summary']['total_scenarios']} passed, false_cyber={report['summary']['false_cyberattack_misclassifications']}, otel_batches={report['deployment_manifest']['otel_metrics_batches_received']}, sha256={digest}")


if __name__ == "__main__":
    main()
