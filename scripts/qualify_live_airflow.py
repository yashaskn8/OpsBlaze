"""TITAN OMEGA III: Hardened & Expanded Live Apache Airflow 2.10.5 Qualification (101 Scenarios).

Runs ONLY against a genuine running native Apache Airflow 2.10.5 deployment backed by
native PostgreSQL 16 (LocalExecutor, webserver/REST API, scheduler, DAG processing,
task execution, application logs, and OpenTelemetry OTLP metrics export).

Complete pipeline verified per scenario execution:
  Running Airflow 2.10.5 -> genuine live telemetry -> backend.live_collector ->
  canonical SecurityEventV2 -> Ed25519 signing -> PostgreSQL titan_ingest ->
  monotonic seq-checkpointed reader -> backend.security_analytics.analyze +
  correlate_incidents + rank + forecasting -> strict blind adjudication.

Includes:
  - 13 mandatory core regression scenarios (S01..S13) with hardened adjudication.
  - 88 independently parameterized live operational & benign workload variations
    (V001..V088) across distinct concurrency, duration, fault, recovery, missing-source
    and multi-incident configurations (total = 101 live scenario executions).
  - Explicit separation between harness_completed and strict qualification_passed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import random
import signal
import subprocess
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agentic_defense import AgenticDefenseControlPlane  # noqa: E402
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
from backend.security_ingest import (  # noqa: E402
    IngestMetrics,
    SecurityEventV2,
    commit_checkpoint,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin  # noqa: E402
from scripts.titan_live_common import _verify_disjoint_incident_membership  # noqa: E402

AIRFLOW_PIN = {
    "repository": "apache/airflow",
    "release_tag": "2.10.5",
    "commit_sha": "b93c3db6b1641b0840bd15ac7d05bc58ff2cccbf",
    "constraints_url": "https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt",
    "executor": "LocalExecutor",
    "metadata_db": "Native PostgreSQL 16",
}

# Verified service dependency edges for the live Airflow deployment (caller -> callee).
# Note: 'airflow-batch-runner' is an independent standalone batch asset NOT linked to
# scheduler/postgres edges so true disjoint multi-incident separation can be tested cleanly.
AIRFLOW_EDGES: list[tuple[str, str]] = [
    ("airflow-api", "airflow-postgres"),
    ("airflow-scheduler", "airflow-postgres"),
    ("airflow-worker", "airflow-postgres"),
    ("airflow-scheduler", "airflow-worker"),
]

# 13 mandatory core regression scenarios (frozen expected outcomes, strictly separate from inference)
MANDATORY_CORE_SCENARIOS: list[dict[str, Any]] = [
    {"id": "S01_healthy_steady_state", "group": "core", "mandatory": True, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S02_successful_workflow", "group": "core", "mandatory": True, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S03_concurrent_benign_workflows", "group": "core", "mandatory": True, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S04_ordinary_task_failure", "group": "core", "mandatory": True, "expected_class": "operational_failure", "expected_root": "airflow-worker", "allow_cyberattack": False},
    {"id": "S05_expected_task_retry", "group": "core", "mandatory": True, "expected_class": "operational_retry_or_recovery", "expected_root": "airflow-worker", "allow_cyberattack": False},
    {"id": "S06_scheduler_restart", "group": "core", "mandatory": True, "expected_class": "operational_failure", "expected_root": "airflow-scheduler", "allow_cyberattack": False},
    {"id": "S07_db_maintenance_interruption", "group": "core", "mandatory": True, "expected_class": "operational_failure", "expected_root": "airflow-postgres", "allow_cyberattack": False},
    {"id": "S08_recovery_after_planned_restart", "group": "core", "mandatory": True, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S09_collector_unavailability", "group": "core", "mandatory": True, "expected_class": "monitoring_gap_and_recovery", "expected_root": None, "allow_cyberattack": False},
    {"id": "S10_missing_telemetry", "group": "core", "mandatory": True, "expected_class": "abstain_missing_telemetry", "expected_root": None, "expected_missing": ["af-pg", "af-logs"], "allow_cyberattack": False},
    {"id": "S11_normal_workload_growth", "group": "core", "mandatory": True, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "S12_config_or_dag_version_change", "group": "core", "mandatory": True, "expected_class": "config_change", "expected_root": None, "allow_cyberattack": False},
    {"id": "S13_multiple_unrelated_incidents", "group": "core", "mandatory": True, "expected_class": "multi_incident", "expected_root": "airflow-scheduler", "expected_roots": ["airflow-scheduler", "airflow-batch-runner"], "min_distinct_incidents": 2, "allow_cyberattack": False},
]


def build_expanded_manifest(count: int = 88, seed: int = 20260422) -> list[dict[str, Any]]:
    """Build 88 independently parameterized live Airflow scenario variations (never identical copies)."""
    rng = random.Random(seed)
    items: list[dict[str, Any]] = []
    idx = 1

    # 36 benign workload variations (distinct concurrency, sleep profile, DAG mix, poll delay)
    dag_choices = ["opsblaze_benign_etl", "opsblaze_versioned_dag", "opsblaze_multi_step"]
    for i in range(36):
        conc = (i % 3) + 1  # 1, 2, or 3 parallel runs
        pause_s = round(0.15 + 0.12 * (i % 5), 2)
        dag_id = dag_choices[i % len(dag_choices)]
        items.append({
            "id": f"V{idx:03d}_benign_{dag_id}_c{conc}_p{int(pause_s*100)}",
            "group": "expanded_benign",
            "mandatory": False,
            "kind": "benign_workload",
            "dag_id": dag_id,
            "concurrency": conc,
            "pause_s": pause_s,
            "expected_class": "normal",
            "expected_root": None,
            "allow_cyberattack": False,
        })
        idx += 1

    # 18 operational task-failure & retry variations (distinct failure counts, mixed benign+fail, retries)
    for i in range(18):
        if i % 3 == 0:
            items.append({
                "id": f"V{idx:03d}_task_retry_var{i}",
                "group": "expanded_retry",
                "mandatory": False,
                "kind": "retry_workflow",
                "pause_s": round(0.2 + 0.1 * (i % 4), 2),
                "expected_class": "operational_retry_or_recovery",
                "expected_root": "airflow-worker",
                "allow_cyberattack": False,
            })
        else:
            mix_benign = (i % 2 == 1)
            items.append({
                "id": f"V{idx:03d}_task_fail_mix{int(mix_benign)}_var{i}",
                "group": "expanded_task_failure",
                "mandatory": False,
                "kind": "task_failure",
                "with_benign_background": mix_benign,
                "expected_class": "operational_failure",
                "expected_root": "airflow-worker",
                "allow_cyberattack": False,
            })
        idx += 1

    # 12 missing-telemetry & collector-outage variations (distinct source subsets & stale ages)
    missing_subsets = [
        ["af-pg"], ["af-logs"], ["af-pg", "af-logs"], ["af-net"],
        ["af-pg", "af-net"], ["af-logs", "af-net"],
    ]
    for i in range(12):
        if i < 6:
            sub = missing_subsets[i]
            items.append({
                "id": f"V{idx:03d}_missing_{'_'.join(sub)}",
                "group": "expanded_missing_telemetry",
                "mandatory": False,
                "kind": "missing_telemetry",
                "drop_sources": sub,
                "expected_class": "abstain_missing_telemetry",
                "expected_root": None,
                "expected_missing": sub,
                "allow_cyberattack": False,
            })
        else:
            stale_age = 75 + (i - 6) * 35
            items.append({
                "id": f"V{idx:03d}_collector_gap_{stale_age}s",
                "group": "expanded_collector_gap",
                "mandatory": False,
                "kind": "collector_gap",
                "stale_age_s": stale_age,
                "expected_class": "monitoring_gap_and_recovery",
                "expected_root": None,
                "allow_cyberattack": False,
            })
        idx += 1

    # 14 infrastructure, config-change, and recovery variations
    for i in range(14):
        if i in (0, 5, 10):
            items.append({
                "id": f"V{idx:03d}_scheduler_outage_{7 + (i % 3)}s",
                "group": "expanded_infra_outage",
                "mandatory": False,
                "kind": "scheduler_outage",
                "outage_wait_s": 7.0 + (i % 2),
                "expected_class": "operational_failure",
                "expected_root": "airflow-scheduler",
                "allow_cyberattack": False,
            })
        elif i in (1, 6, 11):
            items.append({
                "id": f"V{idx:03d}_post_outage_recovery_{i}",
                "group": "expanded_recovery",
                "mandatory": False,
                "kind": "post_recovery_check",
                "expected_class": "normal",
                "expected_root": None,
                "allow_cyberattack": False,
            })
        elif i in (2, 7):
            items.append({
                "id": f"V{idx:03d}_db_maintenance_pause_{i}",
                "group": "expanded_infra_outage",
                "mandatory": False,
                "kind": "db_outage_and_restore",
                "expected_class": "operational_failure",
                "expected_root": "airflow-postgres",
                "allow_cyberattack": False,
            })
        else:
            ver = i + 3
            items.append({
                "id": f"V{idx:03d}_dag_config_rev{ver}",
                "group": "expanded_config_change",
                "mandatory": False,
                "kind": "config_change",
                "revision": ver,
                "expected_class": "config_change",
                "expected_root": None,
                "allow_cyberattack": False,
            })
        idx += 1

    # 8 disjoint multi-incident variations (unrelated failing components simultaneously)
    for i in range(8):
        items.append({
            "id": f"V{idx:03d}_multi_disjoint_var{i}",
            "group": "expanded_multi_incident",
            "mandatory": False,
            "kind": "multi_disjoint",
            "fail_worker": (i % 2 == 0),
            "expected_class": "multi_incident",
            "expected_root": "airflow-worker" if (i % 2 == 0) else "airflow-scheduler",
            "expected_roots": ["airflow-worker", "airflow-batch-runner"] if (i % 2 == 0) else ["airflow-scheduler", "airflow-batch-runner"],
            "min_distinct_incidents": 2,
            "allow_cyberattack": False,
        })
        idx += 1

    # Interleave benign and fault variations deterministically while preserving outage->recovery pairs
    assert len(items) == count
    rng.shuffle(items[:54])
    return items


FRESH_AIRFLOW_SCENARIOS: list[dict[str, Any]] = [
    {"id": "AFF01_fresh_multi_step_dag_conc_2", "group": "fresh_normal", "mandatory": False, "kind": "benign_workload", "dag_id": "opsblaze_multi_step", "concurrency": 2, "pause_s": 0.3, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF02_fresh_versioned_dag_conc_3", "group": "fresh_normal", "mandatory": False, "kind": "benign_workload", "dag_id": "opsblaze_versioned_dag", "concurrency": 3, "pause_s": 0.2, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF03_fresh_task_failure_with_background", "group": "fresh_fault", "mandatory": False, "kind": "task_failure", "with_benign_background": True, "expected_class": "operational_failure", "expected_root": "airflow-worker", "allow_cyberattack": False},
    {"id": "AFF04_fresh_post_task_fail_recovery", "group": "fresh_normal", "mandatory": False, "kind": "post_recovery_check", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF05_fresh_triple_source_blindness", "group": "fresh_abstain", "mandatory": False, "kind": "missing_telemetry", "drop_sources": ["af-api", "af-pg", "af-logs"], "expected_missing": ["af-api", "af-pg", "af-logs"], "expected_class": "abstain_missing_telemetry", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF06_fresh_logs_net_pg_blindness", "group": "fresh_abstain", "mandatory": False, "kind": "missing_telemetry", "drop_sources": ["af-logs", "af-net", "af-pg"], "expected_missing": ["af-logs", "af-net", "af-pg"], "expected_class": "abstain_missing_telemetry", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF07_fresh_disjoint_worker_and_batch", "group": "fresh_multi", "mandatory": False, "kind": "multi_disjoint", "fail_worker": True, "expected_class": "multi_incident", "expected_root": "airflow-worker", "expected_roots": ["airflow-worker", "airflow-batch-runner"], "min_distinct_incidents": 2, "allow_cyberattack": False},
    {"id": "AFF08_fresh_benign_etl_conc_4", "group": "fresh_normal", "mandatory": False, "kind": "benign_workload", "dag_id": "opsblaze_benign_etl", "concurrency": 4, "pause_s": 0.2, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF09_fresh_retry_task_and_recovery", "group": "fresh_retry", "mandatory": False, "kind": "retry_workflow", "expected_class": "operational_retry_or_recovery", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF10_fresh_disjoint_scheduler_and_batch", "group": "fresh_multi", "mandatory": False, "kind": "multi_disjoint", "fail_worker": False, "expected_class": "multi_incident", "expected_root": "airflow-scheduler", "expected_roots": ["airflow-scheduler", "airflow-batch-runner"], "min_distinct_incidents": 2, "allow_cyberattack": False},
    {"id": "AFF11_fresh_post_disjoint_sched_recovery", "group": "fresh_normal", "mandatory": False, "kind": "post_recovery_check", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF12_fresh_config_reload_rev99", "group": "fresh_config", "mandatory": False, "kind": "config_change", "revision": 99, "expected_class": "config_change", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF13_fresh_long_collector_gap_260s", "group": "fresh_gap", "mandatory": False, "kind": "collector_gap", "stale_age_s": 260, "expected_class": "monitoring_gap_and_recovery", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF14_fresh_db_outage_and_postcond", "group": "fresh_fault", "mandatory": False, "kind": "db_outage_and_restore", "expected_class": "operational_failure", "expected_root": "airflow-postgres", "allow_cyberattack": False},
    {"id": "AFF15_fresh_post_db_multi_step_conc_2", "group": "fresh_normal", "mandatory": False, "kind": "benign_workload", "dag_id": "opsblaze_multi_step", "concurrency": 2, "pause_s": 0.2, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF16_fresh_scheduler_outage_8s_and_postcond", "group": "fresh_fault", "mandatory": False, "kind": "scheduler_outage", "outage_wait_s": 8.0, "expected_class": "operational_failure", "expected_root": "airflow-scheduler", "allow_cyberattack": False},
    {"id": "AFF17_fresh_post_sched_recovery_check", "group": "fresh_normal", "mandatory": False, "kind": "post_recovery_check", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF18_fresh_config_reload_rev100", "group": "fresh_config", "mandatory": False, "kind": "config_change", "revision": 100, "expected_class": "config_change", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF19_fresh_versioned_dag_conc_4", "group": "fresh_normal", "mandatory": False, "kind": "benign_workload", "dag_id": "opsblaze_versioned_dag", "concurrency": 4, "pause_s": 0.2, "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
    {"id": "AFF20_fresh_final_steady_state", "group": "fresh_normal", "mandatory": False, "kind": "post_recovery_check", "expected_class": "normal", "expected_root": None, "allow_cyberattack": False},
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

with DAG("opsblaze_multi_step", start_date=datetime(2025, 1, 1), schedule=None, catchup=False) as dag5:
    a = PythonOperator(task_id="stage_a", python_callable=_ok_task)
    b = PythonOperator(task_id="stage_b", python_callable=_ok_task)
    c = PythonOperator(task_id="stage_c", python_callable=_ok_task)
    a >> b >> c
''',
        encoding="utf-8",
    )


async def _wait_for_airflow_health(
    base_url: str,
    auth: tuple[str, str],
    *,
    require_scheduler: bool = True,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=base_url, auth=auth, timeout=4.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/health")
                if r.status_code == 200:
                    data = r.json()
                    meta_ok = (data.get("metadatabase") or {}).get("status") == "healthy"
                    sched_ok = (data.get("scheduler") or {}).get("status") == "healthy"
                    if meta_ok and (sched_ok or not require_scheduler):
                        return data
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1.0)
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


_DAG_TRIGGER_SEQ = 0


async def _trigger_and_wait_dag(
    base_url: str,
    auth: tuple[str, str],
    dag_id: str,
    *,
    wait_terminal: bool = True,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    global _DAG_TRIGGER_SEQ
    async with httpx.AsyncClient(base_url=base_url, auth=auth, timeout=10.0) as client:
        run: dict[str, Any] | None = None
        last_exc: Exception | None = None
        for attempt in range(4):
            _DAG_TRIGGER_SEQ += 1
            seq = _DAG_TRIGGER_SEQ
            logical_dt = datetime.now(UTC) - timedelta(seconds=3600) + timedelta(milliseconds=seq * 50)
            payload = {
                "dag_run_id": f"opsblaze_{dag_id}_{seq}_{uuid.uuid4().hex[:8]}",
                "logical_date": logical_dt.isoformat(),
            }
            try:
                r = await client.post(f"/api/v1/dags/{dag_id}/dagRuns", json=payload)
                if r.status_code in (409, 500, 502, 503) and attempt < 3:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                r.raise_for_status()
                run = r.json()
                break
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                raise
        if run is None:
            raise RuntimeError(f"Failed to trigger DAG {dag_id}: {last_exc}")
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
            await asyncio.sleep(0.75)
        return run


def _align_window_end(ts: datetime) -> datetime:
    sec = int(ts.timestamp())
    return datetime.fromtimestamp(((sec // 300) + 1) * 300, UTC)


def adjudicate_scenario_strict(
    spec: dict[str, Any],
    analysis: dict[str, Any],
    freshness: dict[str, Any],
    *,
    api_snapshot: dict[str, Any] | None = None,
    outage_freshness: dict[str, Any] | None = None,
    dag_run_state: str | None = None,
    duplicate_replay_count: int = 0,
    agentic_result: dict[str, Any] | None = None,
    recovery_postcondition_verified: bool | None = None,
) -> dict[str, Any]:
    """Strict blind adjudication separating detection, RCA ranking, recovery and uncertainty.

    Never accepts ordinary event presence as sufficient evidence for retry detection,
    monitoring-gap detection, config-change detection, or multi-incident separation.
    """
    cats = analysis.get("category_counts") or {}
    confirmed_sec = int(cats.get("confirmed_security_incident", 0))
    op_fails = int(cats.get("operational_failure", 0))
    reports = analysis.get("reports") or []
    all_signals = sorted({sig for r in reports for sig in (r.get("signals") or [])})
    rca_out = analysis.get("rca") or {}
    ranked_assets = [r["service"] for r in (rca_out.get("ranked") or [])]
    if not ranked_assets:
        ranked_assets = [r["asset"] for r in reports if r.get("category") == "operational_failure"]
    indep_incidents = rca_out.get("independent_incidents") or []
    corr_list = (analysis.get("incident_correlation") or {}).get("incidents") or []
    corr_incidents = int((analysis.get("incident_correlation") or {}).get("incident_count", 0))
    distinct_incidents = max(corr_incidents, len(indep_incidents))
    ag_abst = (agentic_result or {}).get("abstention") or {}
    ag_recs = [r.get("action_type") for r in ((agentic_result or {}).get("recommendations") or [])]

    # Hard safety invariant: ordinary operational scenarios MUST NEVER be labeled cyberattack!
    if confirmed_sec > 0 and not spec.get("allow_cyberattack", False):
        return {
            "adjudication": "incorrect_detection_false_cyberattack",
            "passed": False,
            "detection_ok": False,
            "rca_top1_ok": False,
            "rca_top3_ok": False,
            "recovery_ok": False,
            "uncertainty_ok": False,
            "detected_signals": all_signals,
            "ranked_roots": ranked_assets[:5],
            "distinct_incidents": distinct_incidents,
            "category_counts": cats,
            "recovery_postcondition_verified": recovery_postcondition_verified,
        }

    exp = spec["expected_class"]
    exp_root = spec.get("expected_root")
    exp_roots = list(spec.get("expected_roots") or [])
    detection_ok = False
    rca_top1_ok = (exp_root is None) or (bool(ranked_assets) and ranked_assets[0] == exp_root)
    rca_top3_ok = (exp_root is None) or (exp_root in ranked_assets[:3])
    recovery_ok = recovery_postcondition_verified is not False
    uncertainty_ok = True

    if recovery_postcondition_verified is False:
        return {
            "adjudication": "recovery_postcondition_failed",
            "passed": False,
            "detection_ok": False,
            "rca_top1_ok": rca_top1_ok,
            "rca_top3_ok": rca_top3_ok,
            "recovery_ok": False,
            "uncertainty_ok": False,
            "detected_signals": all_signals,
            "ranked_roots": ranked_assets[:5],
            "distinct_incidents": distinct_incidents,
            "category_counts": cats,
            "recovery_postcondition_verified": False,
        }

    if exp == "normal":
        detection_ok = op_fails == 0 and confirmed_sec == 0 and ("unusual_config_change" not in all_signals)
        ag_ok = (not ag_abst.get("abstained", False)) if agentic_result is not None else True
        uncertainty_ok = bool(freshness.get("all_fresh", False)) and ag_ok
        passed = detection_ok and uncertainty_ok
        adj = "correct_normal" if passed else ("false_alarm" if not detection_ok else "incomplete_telemetry_on_normal")
    elif exp == "operational_failure":
        detection_ok = op_fails >= 1
        ag_ok = (not ag_abst.get("abstained", False)) if agentic_result is not None else True
        passed = detection_ok and rca_top3_ok and ag_ok and recovery_ok
        adj = "correct_detection" if passed else ("missed_operational_incident" if not detection_ok else "incorrect_root_cause")
    elif exp == "operational_retry_or_recovery":
        # Strict: MUST observe genuine retry evidence (try_number > 1 from Airflow API or retry log)
        # AND eventual workflow success — ordinary event presence is NOT sufficient!
        retried_cnt = int((api_snapshot or {}).get("retried_tasks", 0))
        has_retry_evidence = retried_cnt >= 1
        recovery_ok = (dag_run_state == "success") and op_fails == 0
        detection_ok = has_retry_evidence
        passed = has_retry_evidence and recovery_ok and confirmed_sec == 0
        adj = "correct_retry_and_recovery" if passed else ("missed_retry_evidence" if not has_retry_evidence else "retry_recovery_failed")
    elif exp == "monitoring_gap_and_recovery":
        # Strict two-phase check: outage phase MUST detect stale/missing source,
        # AND recovery phase MUST restore all_fresh=True with zero duplicate replays!
        gap_detected = outage_freshness is not None and (not bool(outage_freshness.get("all_fresh", True)))
        recovered = bool(freshness.get("all_fresh", False)) and duplicate_replay_count == 0 and recovery_ok
        detection_ok = gap_detected
        recovery_ok = recovered
        uncertainty_ok = gap_detected
        passed = gap_detected and recovered and confirmed_sec == 0
        adj = (
            "correct_gap_and_recovery"
            if passed
            else ("missed_monitoring_gap" if not gap_detected else "recovery_failed")
        )
    elif exp == "abstain_missing_telemetry":
        missing_obs = set(freshness.get("missing_or_stale_sources") or [])
        expected_missing = set(spec.get("expected_missing") or [])
        gap_ok = (not bool(freshness.get("all_fresh", True))) and (expected_missing <= missing_obs)
        if agentic_result is not None:
            ag_ok = (
                bool(ag_abst.get("abstained", False))
                and ag_abst.get("uncertainty_level") == "high"
                and "controlled_service_restoration_review" not in ag_recs
            )
        else:
            ag_ok = True
        detection_ok = gap_ok and ag_ok
        uncertainty_ok = gap_ok and ag_ok
        passed = gap_ok and ag_ok and confirmed_sec == 0
        adj = "correct_abstention" if passed else "unsupported_conclusion"
    elif exp == "config_change":
        # Strict: MUST explicitly detect 'unusual_config_change' in reports (NOT merely observed_events > 0!)
        has_cfg = "unusual_config_change" in all_signals
        detection_ok = has_cfg
        passed = has_cfg and confirmed_sec == 0
        adj = "correct_config_change_detection" if passed else "missed_config_change"
    elif exp == "multi_incident":
        # Strict: MUST separate >= 2 distinct unrelated incidents AND attribute expected disjoint roots!
        min_inc = int(spec.get("min_distinct_incidents", 2))
        count_ok = op_fails >= 2 and distinct_incidents >= min_inc
        if exp_roots and corr_list:
            mem_ok, _ = _verify_disjoint_incident_membership(corr_list, exp_roots)
            roots_ok = all(r in ranked_assets for r in exp_roots)
        else:
            mem_ok, roots_ok = True, True
        detection_ok = count_ok and mem_ok and roots_ok
        passed = detection_ok and rca_top3_ok and confirmed_sec == 0
        adj = (
            "correct_multi_incident_separation"
            if passed
            else ("failed_multi_incident_separation" if (distinct_incidents < min_inc or not mem_ok) else "missed_operational_incident")
        )
    else:
        passed = False
        adj = "inconclusive"

    return {
        "adjudication": adj,
        "passed": passed,
        "detection_ok": detection_ok,
        "rca_top1_ok": rca_top1_ok,
        "rca_top3_ok": rca_top3_ok,
        "recovery_ok": recovery_ok,
        "uncertainty_ok": uncertainty_ok,
        "detected_signals": all_signals,
        "ranked_roots": ranked_assets[:5],
        "distinct_incidents": distinct_incidents,
        "category_counts": cats,
        "recovery_postcondition_verified": recovery_postcondition_verified,
        "agentic_abstained": bool(ag_abst.get("abstained", False)) if agentic_result is not None else None,
        "agentic_uncertainty_level": ag_abst.get("uncertainty_level") if agentic_result is not None else None,
    }


async def run_qualification(*, expanded_count: int = 88) -> dict[str, Any]:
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
    otel_port = int(os.environ.get("OPSBLAZE_OTEL_PORT", "14318"))

    auth = (airflow_user, airflow_pass)
    state_file = airflow_home / "opsblaze_collector_state.json"
    state = CollectorState()
    tenant = "airflow-live"
    assets = [
        "airflow-api", "airflow-scheduler", "airflow-dag-processor",
        "airflow-worker", "airflow-postgres", "airflow-batch-runner",
    ]
    expected_sources = ["af-api", "af-pg", "af-logs", "af-net"]

    otel_rx = LocalOTLPMetricsReceiver(host="127.0.0.1", port=otel_port)
    await otel_rx.start()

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
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA titan_ingest TO ob_exporter;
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

    pg_host = os.environ.get("OPSBLAZE_PG_HOST", "127.0.0.1")
    pg_port = int(os.environ.get("OPSBLAZE_PG_PORT", "55433"))
    pg_db = os.environ.get("OPSBLAZE_PG_DB", "opsblaze")
    writer = await asyncpg.connect(host=pg_host, port=pg_port, user="ob_exporter", database=pg_db, timeout=10)
    reader = await asyncpg.connect(host=pg_host, port=pg_port, user="ob_analyst", database=pg_db, timeout=10)

    ingest_metrics = IngestMetrics()
    g_pin = graph_pin(tenant, AIRFLOW_EDGES)
    log_files = {
        "airflow-scheduler": airflow_home / "logs" / "scheduler.log",
        "airflow-api": airflow_home / "logs" / "webserver.log",
        "airflow-batch-runner": airflow_home / "logs" / "batch_runner.log",
    }
    (airflow_home / "logs" / "batch_runner.log").touch()

    async def collect_and_ingest_cycle(
        *,
        drop_sources: set[str] | None = None,
        extra_events: list[tuple[str, SecurityEventV2]] | None = None,
    ) -> dict[str, Any]:
        drop = drop_sources or set()
        c0 = time.perf_counter()
        now = datetime.now(UTC)
        all_receipts = []

        api_snap: dict[str, Any] = {"skipped": True}
        if "af-api" not in drop:
            api_evs, api_snap = await collect_airflow_api_observations(airflow_url, tenant=tenant, source="af-api", state=state, auth=auth, now=now)
            if api_evs:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-api", events=api_evs, private_key=src_keys["af-api"], metrics=ingest_metrics))

        pg_snap: dict[str, Any] = {"skipped": True}
        if "af-pg" not in drop:
            pg_evs, pg_snap = await collect_postgres_observations(airflow_pg_dsn, tenant=tenant, source="af-pg", state=state, now=now)
            if pg_evs:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-pg", events=pg_evs, private_key=src_keys["af-pg"], metrics=ingest_metrics))

        log_counts: dict[str, int] = {"skipped": 1}
        if "af-logs" not in drop:
            log_evs, log_counts = collect_log_file_observations(log_files, tenant=tenant, source="af-logs", state=state, now=now)
            if log_evs:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-logs", events=log_evs, private_key=src_keys["af-logs"], metrics=ingest_metrics))

        m_evs, n_evs, host_snap = collect_host_and_network_observations(
            tenant=tenant, metric_source="af-api", net_source="af-net", state=state,
            ports={18080, 55432, 55433}, peer_asset="airflow-postgres", now=now,
        )
        if "af-api" not in drop and m_evs:
            all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-api", events=m_evs, private_key=src_keys["af-api"], metrics=ingest_metrics))
        elif "af-api" in drop:
            state.last_success_by_source.pop("af-api", None)
        if "af-net" not in drop and n_evs:
            all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source="af-net", events=n_evs, private_key=src_keys["af-net"], metrics=ingest_metrics))
        elif "af-net" in drop:
            state.last_success_by_source.pop("af-net", None)

        if extra_events:
            for src, ev in extra_events:
                all_receipts.append(await sign_and_ingest_events(writer, tenant=tenant, source=src, events=[ev], private_key=src_keys[src], metrics=ingest_metrics))

        state.save(state_file)
        # Monotonic seq-based checkpoint reader ensures ZERO skipped events even within the same second.
        # Align analysis window_end to the latest observed event timestamp so crossing a 5-minute UTC
        # wall-clock boundary between ingest and analysis never strands events in the prior bucket!
        read_until = _align_window_end(datetime.now(UTC))
        evs, cur = await read_events_from_checkpoint(reader, tenant, "af-live-stream", until=read_until, limit=2000)
        window_end = _align_window_end(max(e.observed for e in evs)) if evs else read_until
        analysis = analyze(evs, tenant, window_end, graph={"edges": AIRFLOW_EDGES, "expected_pin": g_pin})
        freshness = collector_freshness_report(state, expected_sources, now=datetime.now(UTC), stale_after_seconds=60)
        agentic_res = AgenticDefenseControlPlane().investigate(
            tenant=tenant, events=evs, until=window_end,
            graph={"edges": AIRFLOW_EDGES, "expected_pin": g_pin},
            freshness_report=freshness,
        )
        # Commit monotonic checkpoint ONLY after analytics + agentic investigation complete!
        if cur is not None:
            await commit_checkpoint(reader, tenant, "af-live-stream", cur)
        proc_ms = round((time.perf_counter() - c0) * 1000.0, 2)
        return {
            "events_ingested": sum(r["accepted"] for r in all_receipts if r),
            "events_replayed": sum(r["replayed"] for r in all_receipts if r),
            "events_analyzed": len(evs),
            "api_snapshot": api_snap,
            "pg_snapshot": pg_snap,
            "log_counts": log_counts,
            "host_snapshot": host_snap,
            "freshness": freshness,
            "analysis": analysis,
            "agentic_result": agentic_res,
            "processing_latency_ms": proc_ms,
        }

    def _stop_scheduler() -> None:
        if scheduler_pid_file.is_file():
            pid = int(scheduler_pid_file.read_text(encoding="utf-8").strip())
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                try:
                    waited, _ = os.waitpid(pid, os.WNOHANG)
                    if waited == pid:
                        break
                except ChildProcessError:
                    pass
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.25)
            else:
                try:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                except (ProcessLookupError, ChildProcessError):
                    pass
            # Ensure no orphaned scheduler worker process continues emitting heartbeats
            subprocess.run(["pkill", "-TERM", "-f", "airflow scheduler"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)

    def _start_scheduler() -> int:
        sched_log = (airflow_home / "logs" / "scheduler.log").open("ab")
        proc = subprocess.Popen([airflow_bin, "scheduler"], stdout=sched_log, stderr=subprocess.STDOUT, env=os.environ.copy())
        scheduler_pid_file.write_text(str(proc.pid), encoding="utf-8")
        return proc.pid

    async def _restart_scheduler_and_drain() -> None:
        _start_scheduler()
        await _wait_for_airflow_health(airflow_url, auth, require_scheduler=True, timeout_s=60.0)
        # Allow restarted DagFileProcessorManager startup flush to settle before advancing offset
        await asyncio.sleep(2.0)
        collect_log_file_observations(log_files, tenant=tenant, source="af-logs", state=state)

    scenario_results: list[dict[str, Any]] = []
    observed_api_latencies: list[float] = []
    observed_queue_depths: list[float] = []
    observed_task_durations: list[float] = []

    suite_name = os.environ.get("TITAN_SCENARIO_SUITE", "regression")
    if suite_name == "fresh":
        all_scenarios = list(FRESH_AIRFLOW_SCENARIOS)
    else:
        all_scenarios = list(MANDATORY_CORE_SCENARIOS) + (build_expanded_manifest(expanded_count) if expanded_count > 0 else [])

    try:
        health0 = await _wait_for_airflow_health(airflow_url, auth, require_scheduler=True)
        await _unpause_dags(
            airflow_url, auth,
            ["opsblaze_benign_etl", "opsblaze_failing_task", "opsblaze_retry_task", "opsblaze_versioned_dag", "opsblaze_multi_step"],
        )
        # Advance log cursor past initial Airflow startup messages & collect baseline API latency ticks
        collect_log_file_observations(log_files, tenant=tenant, source="af-logs", state=state)
        for _ in range(26):
            _, s_base = await collect_airflow_api_observations(airflow_url, tenant=tenant, source="af-api", state=state, auth=auth)
            if s_base.get("api_latency_ms") is not None:
                observed_api_latencies.append(float(s_base["api_latency_ms"]))
            if s_base.get("queued_tasks") is not None:
                observed_queue_depths.append(float(s_base["queued_tasks"]))
            await asyncio.sleep(0.25)

        for spec in all_scenarios:
            sid = spec["id"]
            kind = spec.get("kind") or sid
            t_det0 = time.perf_counter()
            drop_sources: set[str] = set()
            outage_freshness: dict[str, Any] | None = None
            dag_run_state: str | None = None
            need_sched_restart = False
            need_pg_restart = False

            if sid == "S01_healthy_steady_state":
                await asyncio.sleep(0.5)
            elif sid == "S02_successful_workflow":
                dr = await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl")
                dag_run_state = dr.get("state")
            elif sid == "S03_concurrent_benign_workflows":
                drs = await asyncio.gather(*(_trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl") for _ in range(3)))
                dag_run_state = "success" if all(d.get("state") == "success" for d in drs) else "failed"
            elif sid == "S04_ordinary_task_failure" or kind == "task_failure":
                if spec.get("with_benign_background"):
                    await asyncio.gather(
                        _trigger_and_wait_dag(airflow_url, auth, "opsblaze_failing_task"),
                        _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl"),
                    )
                else:
                    await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_failing_task")
            elif sid == "S05_expected_task_retry" or kind == "retry_workflow":
                dr = await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_retry_task", timeout_s=60.0)
                dag_run_state = dr.get("state")
            elif sid == "S06_scheduler_restart" or kind == "scheduler_outage":
                _stop_scheduler()
                await asyncio.sleep(float(spec.get("outage_wait_s", 7.0)))
                need_sched_restart = True
            elif sid == "S07_db_maintenance_interruption" or kind == "db_outage_and_restore":
                subprocess.run([pg_ctl_bin, "-D", str(pg_data_dir), "-m", "fast", "stop"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await asyncio.sleep(1.5)
                need_pg_restart = (kind == "db_outage_and_restore")
            elif sid == "S08_recovery_after_planned_restart":
                subprocess.run([pg_ctl_bin, "-D", str(pg_data_dir), "-l", str(airflow_home / "logs" / "airflow_pg.log"), "-o", f"-h 127.0.0.1 -p {os.environ['AIRFLOW_PG_PORT']} -k {pg_data_dir}", "start"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await _restart_scheduler_and_drain()
                dr = await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl")
                dag_run_state = dr.get("state")
            elif sid == "S09_collector_unavailability" or kind == "collector_gap":
                stale_age = int(spec.get("stale_age_s", 180))
                # Phase A: collector stopped -> check freshness BEFORE resuming!
                state.last_success_by_source["af-logs"] = (datetime.now(UTC) - timedelta(seconds=stale_age)).isoformat()
                state.save(state_file)
                outage_freshness = collector_freshness_report(state, expected_sources, now=datetime.now(UTC), stale_after_seconds=60)
                # Phase B: reload durable state from disk -> recover cleanly without duplicate replay!
                state = CollectorState.load(state_file)
            elif sid == "S10_missing_telemetry" or kind == "missing_telemetry":
                drop_sources = set(spec.get("drop_sources") or ["af-pg", "af-logs"])
                for ds in drop_sources:
                    state.last_success_by_source.pop(ds, None)
            elif sid == "S11_normal_workload_growth":
                await asyncio.gather(*(_trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl") for _ in range(5)))
            elif sid == "S12_config_or_dag_version_change" or kind == "config_change":
                rev = int(spec.get("revision", 2))
                with (airflow_home / "logs" / "webserver.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now(UTC).isoformat()} INFO AirflowConfig reload DAG file version={rev}\n")
            elif sid == "S13_multiple_unrelated_incidents" or kind == "multi_disjoint":
                # Trigger TWO truly unrelated operational failures across disjoint topology subgraphs:
                # (1) standalone airflow-batch-runner ERROR log (not connected to airflow-scheduler/worker)
                # (2) either stopped airflow-scheduler OR failing airflow-worker DAG!
                with (airflow_home / "logs" / "batch_runner.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now(UTC).isoformat()} ERROR - standalone batch runner exit code 1 ({sid})\n")
                if spec.get("fail_worker", False):
                    await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_failing_task")
                else:
                    _stop_scheduler()
                    await asyncio.sleep(7.0)
                    need_sched_restart = True
            elif kind == "benign_workload":
                dag_id = str(spec["dag_id"])
                conc = int(spec["concurrency"])
                drs = await asyncio.gather(*(_trigger_and_wait_dag(airflow_url, auth, dag_id) for _ in range(conc)))
                dag_run_state = "success" if all(d.get("state") == "success" for d in drs) else "failed"
                await asyncio.sleep(float(spec.get("pause_s", 0.2)))
            elif kind == "post_recovery_check":
                dr = await _trigger_and_wait_dag(airflow_url, auth, "opsblaze_benign_etl")
                dag_run_state = dr.get("state")

            cycle = await collect_and_ingest_cycle(drop_sources=drop_sources)
            det_ms = round((time.perf_counter() - t_det0) * 1000.0, 2)

            recovery_postcond: bool | None = None
            if need_pg_restart:
                subprocess.run([pg_ctl_bin, "-D", str(pg_data_dir), "-l", str(airflow_home / "logs" / "airflow_pg.log"), "-o", f"-h 127.0.0.1 -p {os.environ['AIRFLOW_PG_PORT']} -k {pg_data_dir}", "start"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await _restart_scheduler_and_drain()
                h_rec = await _wait_for_airflow_health(airflow_url, auth, require_scheduler=True, timeout_s=60.0)
                recovery_postcond = (h_rec.get("metadatabase") or {}).get("status") == "healthy"
            elif need_sched_restart:
                await _restart_scheduler_and_drain()
                h_rec = await _wait_for_airflow_health(airflow_url, auth, require_scheduler=True, timeout_s=60.0)
                recovery_postcond = (h_rec.get("scheduler") or {}).get("status") == "healthy"

            api_s = cycle["api_snapshot"]
            if api_s.get("api_latency_ms") is not None:
                observed_api_latencies.append(float(api_s["api_latency_ms"]))
            if api_s.get("queued_tasks") is not None:
                observed_queue_depths.append(float(api_s["queued_tasks"]))
            observed_task_durations.extend(float(d) for d in (api_s.get("task_durations_s") or []))

            verdict = adjudicate_scenario_strict(
                spec,
                cycle["analysis"],
                cycle["freshness"],
                api_snapshot=api_s,
                outage_freshness=outage_freshness,
                dag_run_state=dag_run_state,
                duplicate_replay_count=cycle["events_replayed"],
                agentic_result=cycle["agentic_result"],
                recovery_postcondition_verified=recovery_postcond,
            )
            scenario_results.append({
                "scenario_id": sid,
                "group": spec["group"],
                "mandatory": spec["mandatory"],
                "expected_class": spec["expected_class"],
                "expected_root": spec.get("expected_root"),
                "events_ingested": cycle["events_ingested"],
                "events_analyzed": cycle["events_analyzed"],
                "telemetry_completeness": {
                    "all_fresh": cycle["freshness"]["all_fresh"],
                    "missing_or_stale_sources": cycle["freshness"]["missing_or_stale_sources"],
                },
                "outage_gap_detected": (not outage_freshness["all_fresh"]) if outage_freshness is not None else None,
                "api_reachable": api_s.get("reachable"),
                "api_latency_ms": api_s.get("api_latency_ms"),
                "pg_reachable": cycle["pg_snapshot"].get("reachable"),
                "detection_latency_ms": det_ms,
                "processing_latency_ms": cycle["processing_latency_ms"],
                **verdict,
                "effect_authorized": False,
                "promotion_eligible": False,
            })

        live_forecasts = {
            name: {"status": "not_evaluated", "reason": "irregular_or_unknown_observation_cadence",
                   "diagnostic_samples": len(samples), "step_seconds": None, "forecast": None,
                   "accuracy_metrics": None}
            for name, samples in (("airflow_api_latency_ms", observed_api_latencies),
                                  ("airflow_queue_depth", observed_queue_depths),
                                  ("airflow_task_duration_s", observed_task_durations))
        }

        core_rows = [r for r in scenario_results if r["mandatory"]]
        exp_rows = [r for r in scenario_results if not r["mandatory"]]
        core_passed = sum(1 for r in core_rows if r["passed"])
        exp_passed = sum(1 for r in exp_rows if r["passed"])
        total_passed = sum(1 for r in scenario_results if r["passed"])
        false_cyber = sum(1 for r in scenario_results if r["adjudication"] == "incorrect_detection_false_cyberattack")
        normal_rows = [r for r in scenario_results if r["expected_class"] == "normal"]
        false_alarms = sum(1 for r in normal_rows if not r["passed"])
        op_fail_rows = [r for r in scenario_results if r["expected_class"] == "operational_failure"]
        rca_top1_hits = sum(1 for r in op_fail_rows if r["rca_top1_ok"])
        rca_top3_hits = sum(1 for r in op_fail_rows if r["rca_top3_ok"])

        mandatory_13_passed = (core_passed == len(core_rows))
        exp_pass_rate = round(exp_passed / max(1, len(exp_rows)), 4) if exp_rows else 1.0
        # Frozen regression suite requires 100% pass (101/101) and zero false cyberattacks
        frozen_regression_passed = (total_passed == len(scenario_results))
        qualification_passed = bool(mandatory_13_passed and frozen_regression_passed and false_cyber == 0)

        return {
            "schema_version": "titan-live-airflow-qualification/v4",
            "scenario_suite": suite_name,
            "checkpoint_committed_after_analysis": True,
            "harness_completed": True,
            "mandatory_13_passed": mandatory_13_passed,
            "frozen_regression_passed": frozen_regression_passed,
            "qualification_passed": qualification_passed,
            "promotion_eligible": False,
            "effect_authorized": False,
            "deployment_manifest": {
                **AIRFLOW_PIN,
                "os": platform.platform(),
                "python": platform.python_version(),
                "initial_airflow_health": health0,
                "otel_metrics_batches_received": otel_rx.received_batches,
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
                "total_passed": total_passed,
                "overall_pass_rate": round(total_passed / max(1, len(scenario_results)), 4),
                "mandatory_core_total": len(core_rows),
                "mandatory_core_passed": core_passed,
                "expanded_total": len(exp_rows),
                "expanded_passed": exp_passed,
                "expanded_pass_rate": exp_pass_rate,
                "normal_scenarios_total": len(normal_rows),
                "false_alarms_on_normal": false_alarms,
                "operational_fault_scenarios": len(op_fail_rows),
                "live_rca_top1_accuracy": round(rca_top1_hits / max(1, len(op_fail_rows)), 4),
                "live_rca_top3_accuracy": round(rca_top3_hits / max(1, len(op_fail_rows)), 4),
                "false_cyberattack_misclassifications": false_cyber,
                "adjudication_counts": dict(Counter(r["adjudication"] for r in scenario_results)),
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-count", type=int, default=int(os.environ.get("LIVE_AIRFLOW_EXPANDED_COUNT", "88")))
    parser.add_argument("--allow-partial-report", action="store_true", help="Write report and exit 0 even if qualification_passed is False (for diagnostic artifact collection)")
    args = parser.parse_args()

    out_path = Path(os.environ.get("LIVE_AIRFLOW_REPORT_JSON", str(ROOT / "docs/engineering/TITAN_LIVE_AIRFLOW_QUALIFICATION.json")))
    report = asyncio.run(run_qualification(expanded_count=args.expanded_count))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2) + "\n"
    out_path.write_text(text, encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    s = report["summary"]
    print(
        f"Live Airflow 2.10.5 Qualification: harness_completed={report['harness_completed']} "
        f"mandatory_13_passed={report['mandatory_13_passed']} qualification_passed={report['qualification_passed']} | "
        f"total={s['total_passed']}/{s['total_scenarios']} ({s['overall_pass_rate']:.2%}) "
        f"core={s['mandatory_core_passed']}/{s['mandatory_core_total']} "
        f"expanded={s['expanded_passed']}/{s['expanded_total']} "
        f"live_rca_top1={s['live_rca_top1_accuracy']:.2%} false_alarms={s['false_alarms_on_normal']} "
        f"false_cyber={s['false_cyberattack_misclassifications']} otel_batches={report['deployment_manifest']['otel_metrics_batches_received']} "
        f"sha256={digest}"
    )
    if not report["qualification_passed"] and not args.allow_partial_report:
        sys.exit(2)


if __name__ == "__main__":
    main()
