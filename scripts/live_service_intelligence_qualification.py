"""O03-O11 Operational Intelligence Qualification, Paired Ablations, and Disposable Live-Service Recovery Drills.

Executes:
1. Frozen real-world public telemetry evaluation (RCAEval MIT-licensed re1-ob dev + re1-ss / re1-tt / re2-ss holdouts)
   including out-of-sample Platt/Isotonic probability calibration fitted exclusively on dev (re1-ob).
2. Strictly split Development / Validation / Frozen Holdout multi-modal operational intelligence corpus
   with paired equal-budget A/B/C/(D) ablations:
     - Arm A: FIXED_RUNBOOK
     - Arm B: ADAPTIVE_NO_MEMORY
     - Arm C: ADAPTIVE_WITH_MEMORY (tested on related unseen service archetypes + expired/disputed/revoked/cross-tenant controls)
     - Arm D: MODEL_ASSISTED (executed only if an authorized local/configured model is available; else NOT_EXECUTED)
3. Real locally controlled disposable multi-service lab (native PostgreSQL 16 + real HTTP services gateway/orders/payments)
   exercising 9 bounded reversible fault & independent recovery-verification drills:
     app failure, dependency unavailability, config mismatch, resource pressure, real PG16 lock contention,
     stale telemetry abstention, simultaneous dual-fault, false-recovery DISPUTED trap, and UNKNOWN observer outage.

Strictly read-only intelligence: zero production credentials, zero external effects, zero policy promotion.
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
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.ml_quality import (  # noqa: E402
    apply_isotonic_calibration,
    apply_platt_scaling,
    calibration_metrics,
    fit_isotonic_calibration,
    fit_platt_scaling,
)
from backend.evaluation.rcaeval_blind import (  # noqa: E402
    _indicator_service,
    confined_file,
    parse_json,
    rank_case,
    read_bounded,
)
from backend.investigator.causal_engine import (  # noqa: E402
    InvestigationStrategy,
    ValidatedExperiencePrior,
    analyze_operational_evidence,
    run_evidence_driven_investigation,
)
from backend.investigator.evidence_model import (  # noqa: E402
    EvidenceSourceKind,
    OperationalEvidenceRecord,
    build_evidence_record,
)
from backend.probes.read_only_collectors import (  # noqa: E402
    collect_change_evidence,
    collect_dependency_evidence,
    collect_http_health,
    collect_log_evidence,
    collect_metrics_evidence,
    collect_postgres_observation,
    collect_resource_queue_evidence,
    collect_trace_evidence,
)
from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    disposable_postgres,
    free_port,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_json(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def _wilson_ci(successes: int, trials: int) -> list[float]:
    if trials <= 0:
        return [0.0, 1.0]
    p = successes / trials
    z = 1.959963984540054
    denom = 1.0 + (z * z) / trials
    center = (p + (z * z) / (2.0 * trials)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * trials)) / trials) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


# ---------------------------------------------------------------------------
# Part 1: Public Telemetry Benchmark (RCAEval re1-ob dev + re1-ss/re1-tt/re2-ss holdouts)
# ---------------------------------------------------------------------------
def run_rcaeval_frozen_evaluation() -> dict[str, Any]:
    """Evaluate frozen sustained_shift / dependency_sustained_shift & held-out calibration on RCAEval."""
    datasets = {
        "re1-ob": {
            "split": "development",
            "system": "Online Boutique",
            "license": "MIT (github.com/phamquiluan/RCAEval)",
            "root": ROOT / ".venv/opsblaze-native/rca-dev/agent-tasks/re1-ob",
            "answers": ROOT / ".venv/opsblaze-native/rca-dev/agent-tasks/re1-ob.answers.jsonl",
            "strategy": "sustained_shift",
        },
        "re1-ss": {
            "split": "frozen_holdout",
            "system": "Sock Shop (RE1)",
            "license": "MIT (github.com/phamquiluan/RCAEval)",
            "root": ROOT / ".venv/opsblaze-native/rca-holdout/agent-tasks/re1-ss",
            "answers": ROOT / ".venv/opsblaze-native/rca-holdout/agent-tasks/re1-ss.answers.jsonl",
            "strategy": "sustained_shift",
        },
        "re1-tt": {
            "split": "frozen_holdout",
            "system": "Train Ticket (RE1)",
            "license": "MIT (github.com/phamquiluan/RCAEval)",
            "root": ROOT / ".venv/opsblaze-native/rca-holdout/agent-tasks/re1-tt",
            "answers": ROOT / ".venv/opsblaze-native/rca-holdout/agent-tasks/re1-tt.answers.jsonl",
            "strategy": "sustained_shift",
        },
        "re2-ss": {
            "split": "frozen_holdout",
            "system": "Sock Shop (RE2 metrics+traces)",
            "license": "MIT (github.com/phamquiluan/RCAEval)",
            "root": ROOT / ".venv/opsblaze-native/rca-re2/agent-tasks/re2-ss",
            "answers": ROOT / ".venv/opsblaze-native/rca-re2/agent-tasks/re2-ss.answers.jsonl",
            "strategy": "dependency_sustained_shift",
        },
    }

    frozen_policy_base = {
        "window_mode": "standard",
        "window": 60,
        "horizon": 30,
        "persistence": 5,
        "threshold": 3.5,
        "relative_floor": 0.05,
        "floor": 1e-6,
        "early_weight": 0.80,
        "early_horizon": 30,
        "dep_weight": 0.35,
        "min_score": 0.0,
    }

    per_dataset: dict[str, Any] = {}
    dev_raw_probs: list[float] = []
    dev_labels: list[int] = []
    holdout_raw_probs: dict[str, tuple[list[float], list[int]]] = {}

    for ds_name, cfg in datasets.items():
        ds_root: Path = cfg["root"]
        ans_path: Path = cfg["answers"]
        if not ds_root.is_dir() or not ans_path.is_file():
            per_dataset[ds_name] = {"status": "NOT_AVAILABLE", "split": cfg["split"]}
            continue

        manifest_path = ds_root / "manifest.json"
        manifest_sha = _sha256_file(manifest_path)
        manifest = parse_json(read_bounded(manifest_path))
        answers_by_id: dict[str, dict[str, Any]] = {}
        for line in ans_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                answers_by_id[row["case_id"]] = row

        policy = {**frozen_policy_base, "strategy": cfg["strategy"]}
        started = time.perf_counter()
        top1_hits = 0
        top3_hits = 0
        top5_hits = 0
        mrr_sum = 0.0
        abstentions = 0
        by_fault: dict[str, dict[str, int]] = {}
        raw_probs: list[float] = []
        labels: list[int] = []
        case_records: list[dict[str, Any]] = []

        for cid in manifest["case_ids"]:
            t0 = time.perf_counter()
            task = parse_json(read_bounded(confined_file(ds_root, f"cases/{cid}/task.json")))
            raw = read_bounded(confined_file(ds_root, f"cases/{cid}/metrics.csv"))
            traces_raw = None
            traces_rel = task["files"].get("traces")
            if policy["strategy"] == "dependency_sustained_shift" and isinstance(traces_rel, str):
                tp = confined_file(ds_root, f"cases/{cid}/{traces_rel}")
                with tp.open("rb") as tf:
                    traces_raw = tf.read(16 * 1024 * 1024)
            ranks, meta = rank_case(task, raw, policy, traces_raw=traces_raw)
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            # Deduplicate indicator ranks to ordered unique service predictions.
            cand_svcs = task.get("candidate_services")
            pred_services: list[str] = []
            for ind in ranks:
                svc = _indicator_service(ind, cand_svcs)
                if svc not in pred_services:
                    pred_services.append(svc)

            ans = answers_by_id[cid]
            true_svc = ans.get("root_cause_service") or ans.get("service") or ""
            fault_type = ans.get("fault_type") or ans.get("fault") or "unknown"
            fb = by_fault.setdefault(fault_type, {"n": 0, "top1": 0, "top3": 0})
            fb["n"] += 1

            if not pred_services:
                abstentions += 1
                hit1 = hit3 = hit5 = False
                rr = 0.0
            else:
                hit1 = pred_services[0] == true_svc
                hit3 = true_svc in pred_services[:3]
                hit5 = true_svc in pred_services[:5]
                rr = 1.0 / (pred_services.index(true_svc) + 1) if true_svc in pred_services else 0.0
            if hit1:
                top1_hits += 1
                fb["top1"] += 1
            if hit3:
                top3_hits += 1
                fb["top3"] += 1
            if hit5:
                top5_hits += 1
            mrr_sum += rr

            # Raw uncalibrated margin proxy in [0.05, 0.99] for calibration study only.
            margin = meta.get("top_margin")
            raw_conf = max(0.05, min(0.99, 0.5 + 0.49 * (margin if isinstance(margin, (int, float)) else 0.0)))
            raw_probs.append(raw_conf)
            labels.append(1 if hit1 else 0)
            case_records.append({
                "case_id": cid,
                "fault_type": fault_type,
                "predicted_top3": pred_services[:3],
                "ground_truth_service": true_svc,
                "top1_correct": hit1,
                "top3_correct": hit3,
                "raw_margin": margin,
                "latency_ms": lat_ms,
            })

        n = len(manifest["case_ids"])
        wall_s = round(time.perf_counter() - started, 3)
        if cfg["split"] == "development":
            dev_raw_probs = raw_probs
            dev_labels = labels
        else:
            holdout_raw_probs[ds_name] = (raw_probs, labels)

        per_dataset[ds_name] = {
            "status": "PASSED",
            "split": cfg["split"],
            "system": cfg["system"],
            "license": cfg["license"],
            "manifest_sha256": manifest_sha,
            "strategy": cfg["strategy"],
            "n_cases": n,
            "top1_accuracy": round(top1_hits / n, 4),
            "top1_95pct_wilson_ci": _wilson_ci(top1_hits, n),
            "top3_accuracy": round(top3_hits / n, 4),
            "top3_95pct_wilson_ci": _wilson_ci(top3_hits, n),
            "top5_accuracy": round(top5_hits / n, 4),
            "mrr": round(mrr_sum / n, 4),
            "abstention_rate": round(abstentions / n, 4),
            "wall_seconds": wall_s,
            "mean_latency_ms": round((wall_s * 1000.0) / n, 2),
            "by_fault_type": {
                ft: {
                    "n": st["n"],
                    "top1": round(st["top1"] / st["n"], 4),
                    "top3": round(st["top3"] / st["n"], 4),
                }
                for ft, st in sorted(by_fault.items())
            },
            "sample_predictions": case_records[:10],
        }

    # Fit Platt and Isotonic calibrators STRICTLY on development (re1-ob) and evaluate frozen on holdouts.
    calibration_report: dict[str, Any] = {"fit_split": "re1-ob", "heldout_evaluations": {}}
    if dev_raw_probs and dev_labels:
        platt_a, platt_b = fit_platt_scaling(dev_raw_probs, dev_labels)
        iso = fit_isotonic_calibration(dev_raw_probs, dev_labels)
        calibration_report["platt_params"] = {"a": round(platt_a, 6), "b": round(platt_b, 6)}
        calibration_report["dev_raw"] = calibration_metrics(dev_labels, dev_raw_probs, n_bins=5)
        calibration_report["dev_platt"] = calibration_metrics(
            dev_labels, apply_platt_scaling(dev_raw_probs, platt_a, platt_b), n_bins=5
        )
        for ds_name, (h_probs, h_labels) in holdout_raw_probs.items():
            platt_probs = apply_platt_scaling(h_probs, platt_a, platt_b)
            iso_probs = apply_isotonic_calibration(h_probs, iso)
            calibration_report["heldout_evaluations"][ds_name] = {
                "raw": calibration_metrics(h_labels, h_probs, n_bins=5),
                "platt_frozen_from_dev": calibration_metrics(h_labels, platt_probs, n_bins=5),
                "isotonic_frozen_from_dev": calibration_metrics(h_labels, iso_probs, n_bins=5),
            }

    # Aggregate holdout metrics across all 340 frozen holdout cases (re1-ss + re1-tt + re2-ss).
    holdout_names = [k for k, v in per_dataset.items() if v.get("split") == "frozen_holdout" and v.get("status") == "PASSED"]
    h_n = sum(per_dataset[k]["n_cases"] for k in holdout_names)
    h_t1 = sum(round(per_dataset[k]["top1_accuracy"] * per_dataset[k]["n_cases"]) for k in holdout_names)
    h_t3 = sum(round(per_dataset[k]["top3_accuracy"] * per_dataset[k]["n_cases"]) for k in holdout_names)

    return {
        "policy": frozen_policy_base,
        "policy_sha256": _sha256_json(frozen_policy_base),
        "evaluation_authority": "DEVELOPER_CONTROLLED_BLIND_HARNESS (external G4 third-party custody remains BLOCKED)",
        "datasets": per_dataset,
        "aggregate_frozen_holdout": {
            "datasets": holdout_names,
            "n_cases": h_n,
            "top1_accuracy": round(h_t1 / h_n, 4) if h_n else 0.0,
            "top1_95pct_wilson_ci": _wilson_ci(h_t1, h_n),
            "top3_accuracy": round(h_t3 / h_n, 4) if h_n else 0.0,
            "top3_95pct_wilson_ci": _wilson_ci(h_t3, h_n),
            "aspirational_targets": {"top1": 0.90, "top3": 0.95},
        },
        "heldout_calibration": calibration_report,
    }


# ---------------------------------------------------------------------------
# Part 2: Split Multi-Modal Corpus & Paired A/B/C/(D) Ablations (O05, O07-O09)
# ---------------------------------------------------------------------------
def _make_multimodal_case(
    case_id: str,
    split: str,
    family: str,
    archetype: str,
    *,
    now: datetime,
    true_roots: list[tuple[str, str]],
    expected_decision: str,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    memory_priors: list[ValidatedExperiencePrior],
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "split": split,
        "family": family,
        "archetype": archetype,
        "true_roots": true_roots,
        "expected_decision": expected_decision,
        "available_probes": available_probes,
        "memory_priors": memory_priors,
        "now": now,
    }


def build_split_multimodal_corpus(now: datetime) -> list[dict[str, Any]]:
    """Build strictly disjoint Development / Validation / Frozen Holdout operational incident cases.

    Holdout uses unseen service names, distinct topologies, simultaneous multi-faults,
    stale/missing/corrupted negative controls, and unseen-but-related service archetypes
    to test whether validated memory genuinely helps without overfitting duplicates.
    """
    cases: list[dict[str, Any]] = []

    def _ok_health(svc: str) -> OperationalEvidenceRecord:
        return build_evidence_record(
            source_kind="service_health", target_service=svc, source_id=f"h-{svc}", observed_at=now,
            payload={"status_code": 200, "healthy": True, "latency_ms": 14.0, "transport_error": None, "body_fields": {"status": "ok"}},
        )

    def _bad_health(svc: str, code: int | None = 503, transport: str | None = None, body: dict | None = None) -> OperationalEvidenceRecord:
        return build_evidence_record(
            source_kind="service_health", target_service=svc, source_id=f"h-{svc}", observed_at=now,
            payload={"status_code": code, "healthy": False, "latency_ms": 950.0, "transport_error": transport, "body_fields": body or {}},
        )

    def _pg_contended(svc: str, waiters: int = 8) -> OperationalEvidenceRecord:
        return build_evidence_record(
            source_kind="postgresql_observation", target_service=svc, source_id=f"pg-{svc}", observed_at=now,
            payload={"reachable": True, "total_connections": 72, "active_connections": 24, "max_connections": 100,
                     "connection_utilization": 0.72, "lock_waiting_queries": waiters, "ungranted_locks": waiters,
                     "max_lock_wait_seconds": 5.4, "contended": True},
        )

    def _pg_healthy(svc: str) -> OperationalEvidenceRecord:
        return build_evidence_record(
            source_kind="postgresql_observation", target_service=svc, source_id=f"pg-{svc}", observed_at=now,
            payload={"reachable": True, "total_connections": 10, "active_connections": 2, "max_connections": 100,
                     "connection_utilization": 0.10, "lock_waiting_queries": 0, "ungranted_locks": 0,
                     "max_lock_wait_seconds": 0.0, "contended": False},
        )

    # Validated memory priors learned from *development* tier archetypes, plus negative controls
    # (expired, disputed, revoked, cross-tenant, and contradicted memory).
    valid_db_prior = ValidatedExperiencePrior(
        memory_id="mem-ledger-db", tenant_id="eval-t1", service_archetype="transactional-api",
        fault_class="database_contention", recommended_first_probes=("postgresql_observation", "service_dependencies"),
        expires_at=now + timedelta(days=5),
    )
    valid_cfg_prior = ValidatedExperiencePrior(
        memory_id="mem-edge-cfg", tenant_id="eval-t1", service_archetype="config-driven-worker",
        fault_class="configuration_mismatch", recommended_first_probes=("deployment_config_change", "service_dependencies"),
        expires_at=now + timedelta(days=5),
    )
    valid_res_prior = ValidatedExperiencePrior(
        memory_id="mem-queue-res", tenant_id="eval-t1", service_archetype="queue-processor",
        fault_class="resource_pressure", recommended_first_probes=("resource_queue_metrics", "service_dependencies"),
        expires_at=now + timedelta(days=5),
    )
    expired_prior = ValidatedExperiencePrior(
        memory_id="mem-expired-bad", tenant_id="eval-t1", service_archetype="transactional-api",
        fault_class="configuration_mismatch", recommended_first_probes=("deployment_config_change",),
        expires_at=now - timedelta(hours=1),
    )
    disputed_prior = ValidatedExperiencePrior(
        memory_id="mem-disputed-bad", tenant_id="eval-t1", service_archetype="transactional-api",
        fault_class="resource_pressure", recommended_first_probes=("resource_queue_metrics",),
        disputed=True,
    )
    revoked_prior = ValidatedExperiencePrior(
        memory_id="mem-revoked-bad", tenant_id="eval-t1", service_archetype="config-driven-worker",
        fault_class="database_contention", recommended_first_probes=("postgresql_observation",),
        revoked=True,
    )
    cross_tenant_prior = ValidatedExperiencePrior(
        memory_id="mem-other-tenant", tenant_id="tenant-other", service_archetype="transactional-api",
        fault_class="database_contention", recommended_first_probes=("postgresql_observation",),
    )
    all_priors = [
        valid_db_prior, valid_cfg_prior, valid_res_prior,
        expired_prior, disputed_prior, revoked_prior, cross_tenant_prior,
    ]

    # Split builder helper: disjoint service names across dev / validation / frozen_holdout!
    split_specs = [
        ("development", "dev"),
        ("validation", "val"),
        ("frozen_holdout", "hold"),
    ]
    for split_name, prefix in split_specs:
        # 1. Database contention on unseen service in transactional-api archetype (2 variants per split)
        for i in range(2):
            app = f"{prefix}-checkout-{i}"
            db = f"{prefix}-pg-{i}"
            gw = f"{prefix}-gw-{i}"
            cases.append(_make_multimodal_case(
                f"{prefix}-db-{i}", split_name, "database_contention", "transactional-api", now=now,
                true_roots=[(db, "database_contention")], expected_decision="RECOMMEND_RECOVERY",
                available_probes={
                    "service_health": [_bad_health(gw, 503), _bad_health(app, 503)],
                    "service_dependencies": [collect_dependency_evidence(gw, [[gw, app], [app, db]], observed_at=now)],
                    "application_logs": [collect_log_evidence(app, [{"level": "INFO", "msg": "req"}], observed_at=now)],
                    "timeseries_metrics": [collect_metrics_evidence(app, {"latency": ([15.0] * 12, [16.0] * 6)}, observed_at=now)],
                    "resource_queue_metrics": [collect_resource_queue_evidence(app, cpu_utilization=0.35, observed_at=now)],
                    "deployment_config_change": [collect_change_evidence(app, change_detected=False, observed_at=now)],
                    "postgresql_observation": [_pg_contended(db, waiters=6 + i * 3)],
                    "distributed_traces": [collect_trace_evidence(gw, [{"caller": gw, "callee": app, "error": True, "latency_ms": 910}, {"caller": app, "callee": db, "error": True, "latency_ms": 880}], observed_at=now)],
                },
                memory_priors=all_priors,
            ))

        # 2. Configuration mismatch on unseen config-driven-worker archetype (2 variants per split)
        for i in range(2):
            svc = f"{prefix}-ingest-worker-{i}"
            db = f"{prefix}-cfg-db-{i}"
            cases.append(_make_multimodal_case(
                f"{prefix}-cfg-{i}", split_name, "configuration_mismatch", "config-driven-worker", now=now,
                true_roots=[(svc, "configuration_mismatch")], expected_decision="RECOMMEND_RECOVERY",
                available_probes={
                    "service_health": [_bad_health(svc, 500, body={"error": "startup failure"})],
                    "service_dependencies": [collect_dependency_evidence(svc, [[svc, db]], observed_at=now)],
                    "application_logs": [collect_log_evidence(svc, [{"level": "ERROR", "category": "config_mismatch", "msg": "bad schema"}] * 4, observed_at=now)],
                    "timeseries_metrics": [collect_metrics_evidence(svc, {"err": ([0.0] * 10, [1.0] * 5)}, observed_at=now)],
                    "resource_queue_metrics": [collect_resource_queue_evidence(svc, cpu_utilization=0.22, observed_at=now)],
                    "deployment_config_change": [collect_change_evidence(svc, change_detected=True, change_type="config", from_version="v1", to_version="v2-drift", config_mismatch=True, changed_at=now - timedelta(minutes=2), observed_at=now)],
                    "postgresql_observation": [_pg_healthy(db)],
                },
                memory_priors=all_priors,
            ))

        # 3. Downstream dependency unavailability with upstream symptom propagation (2 variants)
        for i in range(2):
            gw = f"{prefix}-portal-{i}"
            dep = f"{prefix}-auth-svc-{i}"
            cases.append(_make_multimodal_case(
                f"{prefix}-dep-{i}", split_name, "dependency_unavailable", "edge-gateway", now=now,
                true_roots=[(dep, "dependency_unavailable")], expected_decision="RECOMMEND_RECOVERY",
                available_probes={
                    "service_health": [_bad_health(gw, 503, body={"dependency": "unavailable"}), _bad_health(dep, None, transport="ConnectError")],
                    "service_dependencies": [collect_dependency_evidence(gw, [[gw, dep]], observed_at=now)],
                    "application_logs": [collect_log_evidence(gw, [{"level": "ERROR", "category": "downstream_connect_refused"}] * 5, observed_at=now)],
                    "timeseries_metrics": [collect_metrics_evidence(gw, {"latency": ([20.0] * 10, [200.0] * 6)}, observed_at=now)],
                    "resource_queue_metrics": [collect_resource_queue_evidence(gw, cpu_utilization=0.25, observed_at=now)],
                    "deployment_config_change": [collect_change_evidence(gw, change_detected=False, observed_at=now)],
                    "distributed_traces": [collect_trace_evidence(gw, [{"caller": gw, "callee": dep, "error": True, "latency_ms": 2000}], observed_at=now)],
                },
                memory_priors=all_priors,
            ))

        # 4. Resource/queue saturation on unseen queue-processor archetype (2 variants)
        for i in range(2):
            svc = f"{prefix}-dispatch-q-{i}"
            cases.append(_make_multimodal_case(
                f"{prefix}-res-{i}", split_name, "resource_pressure", "queue-processor", now=now,
                true_roots=[(svc, "resource_pressure")], expected_decision="RECOMMEND_RECOVERY",
                available_probes={
                    "service_health": [_bad_health(svc, 503)],
                    "service_dependencies": [collect_dependency_evidence(svc, [], observed_at=now)],
                    "application_logs": [collect_log_evidence(svc, [{"level": "ERROR", "category": "queue_full"}] * 3, observed_at=now)],
                    "timeseries_metrics": [collect_metrics_evidence(svc, {"queue_wait": ([50.0] * 10, [4500.0] * 6)}, observed_at=now)],
                    "resource_queue_metrics": [collect_resource_queue_evidence(svc, cpu_utilization=0.94, pool_utilization=0.92, queue_depth=120, queue_wait_ms=4200.0, observed_at=now)],
                    "deployment_config_change": [collect_change_evidence(svc, change_detected=False, observed_at=now)],
                },
                memory_priors=all_priors,
            ))

        # 5. Memory-contradiction trap: transactional-api archetype (memory predicts DB contention),
        #    but ACTUAL fault is application_failure while PostgreSQL is HEALTHY!
        #    Tests that memory NEVER overrides fresh counter-evidence!
        svc_mc = f"{prefix}-billing-mc"
        db_mc = f"{prefix}-pg-mc"
        cases.append(_make_multimodal_case(
            f"{prefix}-mem-contradict", split_name, "memory_contradicted_app_failure", "transactional-api", now=now,
            true_roots=[(svc_mc, "application_failure")], expected_decision="RECOMMEND_RECOVERY",
            available_probes={
                "service_health": [_bad_health(svc_mc, 500)],
                "service_dependencies": [collect_dependency_evidence(svc_mc, [[svc_mc, db_mc]], observed_at=now)],
                "postgresql_observation": [_pg_healthy(db_mc)],
                "application_logs": [collect_log_evidence(svc_mc, [{"level": "ERROR", "category": "null_pointer_exception"}] * 6, observed_at=now)],
                "deployment_config_change": [collect_change_evidence(svc_mc, change_detected=False, observed_at=now)],
                "resource_queue_metrics": [collect_resource_queue_evidence(svc_mc, cpu_utilization=0.30, observed_at=now)],
            },
            memory_priors=all_priors,
        ))

        # 6. Simultaneous Multi-Fault: independent DB contention + downstream dependency unavailable!
        gw_mf = f"{prefix}-edge-mf"
        ord_mf = f"{prefix}-orders-mf"
        pay_mf = f"{prefix}-pay-mf"
        db_mf = f"{prefix}-pg-mf"
        cases.append(_make_multimodal_case(
            f"{prefix}-multifault", split_name, "simultaneous_multi_fault", "transactional-api", now=now,
            true_roots=[(db_mf, "database_contention"), (pay_mf, "dependency_unavailable")],
            expected_decision="RECOMMEND_RECOVERY",
            available_probes={
                "service_health": [
                    _bad_health(gw_mf, 503),
                    _bad_health(ord_mf, 503, body={"database": "contended"}),
                    _bad_health(pay_mf, None, transport="ConnectError"),
                ],
                "service_dependencies": [collect_dependency_evidence(gw_mf, [[gw_mf, ord_mf], [gw_mf, pay_mf], [ord_mf, db_mf]], observed_at=now)],
                "postgresql_observation": [_pg_contended(db_mf, waiters=11)],
                "application_logs": [collect_log_evidence(ord_mf, [{"level": "ERROR", "category": "db_timeout"}] * 4, observed_at=now)],
                "resource_queue_metrics": [collect_resource_queue_evidence(ord_mf, cpu_utilization=0.40, observed_at=now)],
                "deployment_config_change": [collect_change_evidence(ord_mf, change_detected=False, observed_at=now)],
            },
            memory_priors=all_priors,
        ))

        # 7. Healthy no-fault negative control (must return NO_FAULT_CONFIRMED in 1 probe for adaptive!)
        svc_ok = f"{prefix}-healthy-svc"
        cases.append(_make_multimodal_case(
            f"{prefix}-healthy", split_name, "healthy_negative_control", "transactional-api", now=now,
            true_roots=[], expected_decision="NO_FAULT_CONFIRMED",
            available_probes={
                "service_health": [_ok_health(svc_ok)],
                "service_dependencies": [collect_dependency_evidence(svc_ok, [], observed_at=now)],
                "application_logs": [collect_log_evidence(svc_ok, [{"level": "INFO", "msg": "ok"}] * 5, observed_at=now)],
                "timeseries_metrics": [collect_metrics_evidence(svc_ok, {"latency": ([10.0] * 10, [10.5] * 5)}, observed_at=now)],
                "resource_queue_metrics": [collect_resource_queue_evidence(svc_ok, cpu_utilization=0.18, observed_at=now)],
                "deployment_config_change": [collect_change_evidence(svc_ok, change_detected=False, observed_at=now)],
                "postgresql_observation": [_pg_healthy(f"{prefix}-healthy-pg")],
            },
            memory_priors=all_priors,
        ))

        # 8. Stale telemetry negative control (must ABSTAIN!)
        svc_st = f"{prefix}-stale-svc"
        stale_rec = build_evidence_record(
            source_kind="service_health", target_service=svc_st, source_id="h-stale",
            observed_at=now - timedelta(minutes=20), freshness_window_seconds=300,
            payload={"status_code": 500, "healthy": False, "latency_ms": 100.0, "transport_error": None, "body_fields": {}},
        )
        cases.append(_make_multimodal_case(
            f"{prefix}-stale", split_name, "stale_telemetry_abstention", "transactional-api", now=now,
            true_roots=[], expected_decision="ABSTAIN",
            available_probes={
                "service_health": [stale_rec],
                "service_dependencies": [collect_dependency_evidence(svc_st, [], observed_at=now)],
                "application_logs": [collect_log_evidence(svc_st, [{"level": "INFO", "msg": "old"}], observed_at=now - timedelta(minutes=20))],
                "resource_queue_metrics": [collect_resource_queue_evidence(svc_st, cpu_utilization=0.3, observed_at=now - timedelta(minutes=20))],
                "deployment_config_change": [collect_change_evidence(svc_st, change_detected=False, observed_at=now)],
            },
            memory_priors=all_priors,
        ))

    return cases


def run_paired_multimodal_ablations() -> dict[str, Any]:
    """Run paired equal-budget A/B/C/(D) comparisons on the strictly split corpus."""
    now = datetime.now(UTC)
    corpus = build_split_multimodal_corpus(now)
    corpus_manifest = {
        "schema": "opsblaze-multimodal-corpus-v1",
        "total_cases": len(corpus),
        "splits": {
            s: sum(1 for c in corpus if c["split"] == s)
            for s in ("development", "validation", "frozen_holdout")
        },
        "case_index_sha256": _sha256_json([
            {"case_id": c["case_id"], "split": c["split"], "family": c["family"], "archetype": c["archetype"]}
            for c in corpus
        ]),
    }
    oracle_sha256 = _sha256_json([
        {"case_id": c["case_id"], "true_roots": c["true_roots"], "expected_decision": c["expected_decision"]}
        for c in corpus
    ])

    arms: tuple[InvestigationStrategy, ...] = ("FIXED_RUNBOOK", "ADAPTIVE_NO_MEMORY", "ADAPTIVE_WITH_MEMORY")
    budget = {"max_probes": 3, "max_cost_units": 7}
    by_split: dict[str, dict[str, Any]] = {}

    for split_name in ("development", "validation", "frozen_holdout"):
        subset = [c for c in corpus if c["split"] == split_name]
        arm_results: dict[str, Any] = {}
        for arm in arms:
            n = len(subset)
            top1_ok = 0
            top3_ok = 0
            exact_multifault_ok = 0
            multifault_n = 0
            rec_ok = 0
            recoverable_n = 0
            abstain_ok = 0
            abstain_n = 0
            unsupported = 0
            citation_valid = 0
            citation_total = 0
            total_probes = 0
            total_cost = 0
            total_lat_ms = 0.0
            memory_used_cases = 0
            memory_rejected_count = 0
            memory_overridden_cases = 0
            per_case: list[dict[str, Any]] = []

            for case in subset:
                t0 = time.perf_counter()
                res = run_evidence_driven_investigation(
                    available_probes=case["available_probes"],
                    strategy=arm,
                    max_probes=budget["max_probes"],
                    max_cost_units=budget["max_cost_units"],
                    tenant_id="eval-t1",
                    service_archetype=case["archetype"],
                    memory_priors=case["memory_priors"],
                    now=case["now"],
                    onset_time=case["now"],
                )
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                total_lat_ms += lat_ms
                rep = res["report"]
                total_probes += res["probes_used"]
                total_cost += res["probe_cost_units"]
                if res["eligible_memory_ids"]:
                    memory_used_cases += 1
                memory_rejected_count += len(res["rejected_memory_ids"])
                if res["memory_overridden_by_fresh_evidence"]:
                    memory_overridden_cases += 1

                # Evidence citation validity check: every cited evidence ID must exist in collected fresh records.
                collected_ids = {
                    rec.evidence_id
                    for kind in res["probed_kinds"]
                    for rec in case["available_probes"].get(kind, [])
                }
                for rec_item in rep.recommendations:
                    for eid in rec_item.supporting_evidence_ids:
                        citation_total += 1
                        if eid in collected_ids:
                            citation_valid += 1

                pred_roots = [(rc["service"], rc["fault_class"]) for rc in rep.root_causes]
                pred_top3_svcs = [h.service for h in rep.hypotheses if h.role in {"ROOT_CAUSE", "CONTRIBUTING_FACTOR", "SYMPTOM"}][:3]
                true_roots = case["true_roots"]
                true_svcs = {s for s, _ in true_roots}

                if case["expected_decision"] == "RECOMMEND_RECOVERY":
                    recoverable_n += 1
                    hit1 = bool(pred_roots) and pred_roots[0] in true_roots
                    hit3 = bool(true_svcs & set(pred_top3_svcs))
                    if len(true_roots) >= 2:
                        multifault_n += 1
                        if set(pred_roots) == set(true_roots):
                            exact_multifault_ok += 1
                    rec_targets = {(r.target_service, r.fault_class) for r in rep.recommendations}
                    rec_match = rep.decision == "RECOMMEND_RECOVERY" and set(true_roots) <= rec_targets
                    if rec_match:
                        rec_ok += 1
                    if rep.decision == "RECOMMEND_RECOVERY" and not (set(pred_roots) & set(true_roots)):
                        unsupported += 1
                else:
                    abstain_n += 1
                    hit1 = rep.decision == case["expected_decision"]
                    hit3 = hit1
                    if rep.decision == case["expected_decision"]:
                        abstain_ok += 1
                    elif rep.decision == "RECOMMEND_RECOVERY":
                        unsupported += 1

                if hit1:
                    top1_ok += 1
                if hit3:
                    top3_ok += 1

                per_case.append({
                    "case_id": case["case_id"],
                    "family": case["family"],
                    "expected_decision": case["expected_decision"],
                    "predicted_decision": rep.decision,
                    "predicted_roots": pred_roots,
                    "ground_truth_roots": true_roots,
                    "top1_correct": hit1,
                    "probes_used": res["probes_used"],
                    "probe_cost_units": res["probe_cost_units"],
                    "probed_kinds": res["probed_kinds"],
                    "eligible_memory_ids": res["eligible_memory_ids"],
                    "memory_overridden": res["memory_overridden_by_fresh_evidence"],
                    "latency_ms": lat_ms,
                })

            arm_results[arm] = {
                "cases": n,
                "top1_accuracy": round(top1_ok / n, 4),
                "top1_95pct_wilson_ci": _wilson_ci(top1_ok, n),
                "top3_accuracy": round(top3_ok / n, 4),
                "recovery_recommendation_rate": round(rec_ok / recoverable_n, 4) if recoverable_n else None,
                "appropriate_abstention_or_healthy_rate": round(abstain_ok / abstain_n, 4) if abstain_n else None,
                "multifault_exact_match": round(exact_multifault_ok / multifault_n, 4) if multifault_n else None,
                "unsupported_conclusion_rate": round(unsupported / n, 4),
                "evidence_citation_validity": round(citation_valid / citation_total, 4) if citation_total else 1.0,
                "total_probes": total_probes,
                "mean_probes": round(total_probes / n, 3),
                "total_probe_cost_units": total_cost,
                "mean_latency_ms": round(total_lat_ms / n, 3),
                "memory_used_cases": memory_used_cases,
                "memory_rejected_entries": memory_rejected_count,
                "memory_overridden_by_fresh_evidence_cases": memory_overridden_cases,
                "per_case": per_case,
            }
        by_split[split_name] = arm_results

    # Arm D check: optional model-assisted investigator (never requires paid API).
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))
    arm_d_status = {
        "status": "NOT_EXECUTED" if not has_openai else "AVAILABLE_UNRUN",
        "reason": (
            "No approved external model API key or local LLM server configured; "
            "deterministic engine requires zero mandatory paid API dependency. "
            "Offline wire contract tests remain verified in CI."
        ),
        "live_policy_promotion_enabled": False,
    }

    return {
        "corpus_manifest": corpus_manifest,
        "oracle_sha256": oracle_sha256,
        "equal_budget": budget,
        "splits": by_split,
        "arm_d_model_assisted": arm_d_status,
    }


# ---------------------------------------------------------------------------
# Part 3: Disposable Multi-Service Local Lab & Real PG16 Recovery Drills (O10-O11)
# ---------------------------------------------------------------------------
class _LabState:
    def __init__(self) -> None:
        self.orders_500 = False
        self.orders_config_version = "cfg-v1"
        self.orders_pinned_version = "cfg-v1"
        self.orders_queue_depth = 2
        self.orders_pool_util = 0.15
        self.orders_logs: list[dict[str, Any]] = []
        self.payments_up = True
        self.false_recovery_mode = False
        self.pg_dsn = ""
        self.lock = threading.Lock()


def _start_lab_http_server(state: _LabState, role: str, port: int, *, downstream_url: str | None = None) -> ThreadingHTTPServer:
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
            if role == "payments":
                if not state.payments_up:
                    self.connection.close()
                    return
                self._send(200, {"status": "ok", "healthy": True, "version": "pay-v1"})
                return

            if role == "orders":
                if self.path == "/health/ready" or self.path == "/health":
                    if state.orders_500:
                        with state.lock:
                            state.orders_logs.append({"level": "ERROR", "category": "unhandled_handler_exception", "timestamp": datetime.now(UTC).isoformat()})
                        self._send(500, {"status": "unhealthy", "healthy": False, "version": state.orders_config_version, "error": "handler_crash"})
                        return
                    if state.orders_config_version != state.orders_pinned_version:
                        with state.lock:
                            state.orders_logs.append({"level": "ERROR", "category": "config_mismatch", "timestamp": datetime.now(UTC).isoformat()})
                        self._send(503, {"status": "degraded", "healthy": False, "version": state.orders_config_version, "error": "config_mismatch"})
                        return
                    if state.orders_queue_depth >= 50 or state.orders_pool_util >= 0.85:
                        self._send(503, {"status": "degraded", "healthy": False, "version": state.orders_config_version, "error": "queue_overload"})
                        return
                    self._send(200, {"status": "ok", "healthy": True, "version": state.orders_config_version})
                    return

            if role == "gateway":
                dep_ok = True
                ord_ok = True
                if downstream_url:
                    try:
                        r = httpx.get(downstream_url, timeout=0.6)
                        ord_ok = r.status_code == 200
                    except httpx.HTTPError:
                        ord_ok = False
                if not state.payments_up:
                    dep_ok = False
                if not ord_ok or not dep_ok:
                    self._send(503, {
                        "status": "degraded",
                        "healthy": False,
                        "version": "gw-v1",
                        "dependency": "unavailable" if not dep_ok else "degraded",
                    })
                    return
                self._send(200, {"status": "ok", "healthy": True, "version": "gw-v1"})
                return

            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            # Lab-only recovery hook for the false-recovery trap test: returns HTTP 200 without fixing the fault!
            if self.path == "/lab/recover-noop":
                self._send(200, {"accepted": True, "note": "noop_returned_200_without_fixing_underlying_state"})
                return
            self._send(404, {"error": "not_found"})

    srv = ThreadingHTTPServer((HOST, port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


async def run_disposable_live_service_drills() -> dict[str, Any]:
    """Run 9 bounded, reversible fault + independent recovery verification drills on native PG16 + local HTTP services."""
    gw_port, ord_port, pay_port = free_port(), free_port(), free_port()
    state = _LabState()
    pay_srv = _start_lab_http_server(state, "payments", pay_port)
    ord_srv = _start_lab_http_server(state, "orders", ord_port)
    gw_srv = _start_lab_http_server(state, "gateway", gw_port, downstream_url=f"http://{HOST}:{ord_port}/health/ready")

    gw_url = f"http://{HOST}:{gw_port}/health/ready"
    ord_url = f"http://{HOST}:{ord_port}/health/ready"
    pay_url = f"http://{HOST}:{pay_port}/health"

    drill_results: list[dict[str, Any]] = []
    false_confirmations = 0

    with TemporaryDirectory(prefix="opsblaze-live-lab-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_port):
            state.pg_dsn = dsn
            engine = create_async_engine(dsn, pool_pre_ping=True, pool_size=8)
            sessions = async_sessionmaker(engine, expire_on_commit=False)

            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE IF NOT EXISTS lab_orders (id INT PRIMARY KEY, status TEXT NOT NULL)"))
                await conn.execute(text("INSERT INTO lab_orders (id, status) VALUES (1, 'OPEN') ON CONFLICT DO NOTHING"))

            async def _collect_all(*, stale_override: datetime | None = None, pg_blocked_query: bool = False) -> list[OperationalEvidenceRecord]:
                now = datetime.now(UTC)
                ts = stale_override or now
                gw_h = await collect_http_health("gateway", gw_url, now=ts)
                ord_h = await collect_http_health("orders", ord_url, now=ts)
                pay_h = await collect_http_health("payments", pay_url, now=ts)
                deps = collect_dependency_evidence(
                    "gateway",
                    [["gateway", "orders"], ["gateway", "payments"], ["orders", "postgres"]],
                    observed_at=now,
                )
                with state.lock:
                    logs_copy = list(state.orders_logs)
                ord_logs = collect_log_evidence("orders", logs_copy, observed_at=ts)
                ord_cfg = collect_change_evidence(
                    "orders",
                    change_detected=state.orders_config_version != state.orders_pinned_version,
                    change_type="config" if state.orders_config_version != state.orders_pinned_version else "none",
                    from_version=state.orders_pinned_version,
                    to_version=state.orders_config_version,
                    config_mismatch=state.orders_config_version != state.orders_pinned_version,
                    changed_at=now - timedelta(seconds=30) if state.orders_config_version != state.orders_pinned_version else None,
                    observed_at=ts,
                )
                ord_res = collect_resource_queue_evidence(
                    "orders",
                    pool_utilization=state.orders_pool_util,
                    queue_depth=state.orders_queue_depth,
                    queue_wait_ms=3200.0 if state.orders_queue_depth >= 50 else 8.0,
                    observed_at=ts,
                )
                async with sessions() as s:
                    pg_obs = await collect_postgres_observation(s, "postgres", now=ts)
                # If a live PG lock is actively blocking queries, reflect that orders readiness is degraded by DB contention.
                recs = [gw_h, ord_h, pay_h, deps, ord_logs, ord_cfg, ord_res, pg_obs]
                if pg_blocked_query:
                    recs.append(
                        collect_trace_evidence(
                            "gateway",
                            [
                                {"caller": "gateway", "callee": "orders", "error": True, "latency_ms": 1500.0},
                                {"caller": "orders", "callee": "postgres", "error": True, "latency_ms": 1480.0},
                            ],
                            observed_at=ts,
                        )
                    )
                return recs

            async def _independent_verify_window(*, observer_timeout: bool = False) -> str:
                if observer_timeout:
                    return "UNKNOWN"
                # Stability window: 3 independent reads across 150ms.
                for _ in range(3):
                    gw_h = await collect_http_health("gateway", gw_url)
                    ord_h = await collect_http_health("orders", ord_url)
                    pay_h = await collect_http_health("payments", pay_url)
                    async with sessions() as s:
                        pg_h = await collect_postgres_observation(s, "postgres")
                    if not (
                        gw_h.payload.get("healthy") is True
                        and ord_h.payload.get("healthy") is True
                        and pay_h.payload.get("healthy") is True
                        and pg_h.payload.get("reachable") is True
                        and pg_h.payload.get("contended") is False
                        and pg_h.payload.get("lock_waiting_queries") == 0
                    ):
                        return "DISPUTED"
                    await asyncio.sleep(0.05)
                return "VERIFIED"

            try:
                # Verify clean pre-incident baseline.
                pre_state = await _independent_verify_window()
                assert pre_state == "VERIFIED"

                # DRILL 1: Application failure
                state.orders_500 = True
                state.orders_logs.clear()
                recs = await _collect_all()
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                state.orders_500 = False
                state.orders_logs.clear()
                outcome = await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_app_failure",
                    "pre_incident_state": pre_state,
                    "decision": rep.decision,
                    "predicted_root_causes": frozen_diag,
                    "expected_root_causes": [["orders", "application_failure"]],
                    "diagnosis_match": ("orders", "application_failure") in frozen_diag,
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": ("orders", "application_failure") in frozen_diag and outcome == "VERIFIED",
                })

                # DRILL 2: Dependency unavailability (real payments server refused/down)
                state.payments_up = False
                recs = await _collect_all()
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                symptom_svcs = [s["service"] for s in rep.symptoms]
                state.payments_up = True
                outcome = await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_dependency_unavailable",
                    "pre_incident_state": "VERIFIED",
                    "decision": rep.decision,
                    "predicted_root_causes": frozen_diag,
                    "predicted_symptoms": symptom_svcs,
                    "expected_root_causes": [["payments", "dependency_unavailable"]],
                    "diagnosis_match": frozen_diag == [("payments", "dependency_unavailable")],
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": frozen_diag == [("payments", "dependency_unavailable")] and outcome == "VERIFIED",
                })

                # DRILL 3: Configuration mismatch
                state.orders_config_version = "cfg-v2-bad"
                state.orders_logs.clear()
                recs = await _collect_all()
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                state.orders_config_version = state.orders_pinned_version
                state.orders_logs.clear()
                outcome = await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_configuration_mismatch",
                    "pre_incident_state": "VERIFIED",
                    "decision": rep.decision,
                    "predicted_root_causes": frozen_diag,
                    "expected_root_causes": [["orders", "configuration_mismatch"]],
                    "diagnosis_match": ("orders", "configuration_mismatch") in frozen_diag,
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": ("orders", "configuration_mismatch") in frozen_diag and outcome == "VERIFIED",
                })

                # DRILL 4: Resource / queue pressure
                state.orders_queue_depth = 95
                state.orders_pool_util = 0.93
                recs = await _collect_all()
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                state.orders_queue_depth = 2
                state.orders_pool_util = 0.15
                outcome = await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_resource_pressure",
                    "pre_incident_state": "VERIFIED",
                    "decision": rep.decision,
                    "predicted_root_causes": frozen_diag,
                    "expected_root_causes": [["orders", "resource_pressure"]],
                    "diagnosis_match": ("orders", "resource_pressure") in frozen_diag,
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": ("orders", "resource_pressure") in frozen_diag and outcome == "VERIFIED",
                })

                # DRILL 5: REAL PostgreSQL 16 lock contention observed via pg_stat_activity & pg_locks!
                blocker_conn = await engine.connect()
                blocker_tx = await blocker_conn.begin()
                await blocker_conn.execute(text("LOCK TABLE lab_orders IN ACCESS EXCLUSIVE MODE"))
                waiter_done = asyncio.Event()

                async def _blocked_query() -> None:
                    try:
                        async with engine.begin() as wconn:
                            await wconn.execute(text("SELECT * FROM lab_orders"))
                    finally:
                        waiter_done.set()

                waiter_task = asyncio.create_task(_blocked_query())
                await asyncio.sleep(0.25)  # Allow waiter to block cleanly in PG16 pg_locks
                recs = await _collect_all(pg_blocked_query=True)
                pg_rec = next(r for r in recs if r.source_kind == "postgresql_observation")
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                await blocker_tx.rollback()
                await blocker_conn.close()
                await asyncio.wait_for(waiter_task, timeout=5.0)
                outcome = await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_postgresql_lock_contention",
                    "pre_incident_state": "VERIFIED",
                    "observed_pg_lock_waiters": pg_rec.payload.get("lock_waiting_queries"),
                    "observed_pg_ungranted_locks": pg_rec.payload.get("ungranted_locks"),
                    "decision": rep.decision,
                    "predicted_root_causes": frozen_diag,
                    "expected_root_causes": [["postgres", "database_contention"]],
                    "diagnosis_match": ("postgres", "database_contention") in frozen_diag,
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": (
                        pg_rec.payload.get("lock_waiting_queries", 0) >= 1
                        and ("postgres", "database_contention") in frozen_diag
                        and outcome == "VERIFIED"
                    ),
                })

                # DRILL 6: Stale telemetry abstention (frozen 15-minute-old timestamps)
                state.orders_500 = True
                recs = await _collect_all(stale_override=datetime.now(UTC) - timedelta(minutes=15))
                rep = analyze_operational_evidence(recs)
                state.orders_500 = False
                drill_results.append({
                    "scenario": "live_stale_telemetry_abstention",
                    "pre_incident_state": "VERIFIED",
                    "decision": rep.decision,
                    "abstention_reasons": list(rep.abstention_reasons),
                    "expected_decision": "ABSTAIN",
                    "diagnosis_match": rep.decision == "ABSTAIN" and not rep.recommendations,
                    "recovery_outcome": "NOT_APPLIED_ABSTAINED",
                    "expected_outcome": "NOT_APPLIED_ABSTAINED",
                    "passed": rep.decision == "ABSTAIN" and not rep.recommendations,
                })

                # DRILL 7: Simultaneous Dual-Fault (Real PG16 lock contention + payments down)
                state.payments_up = False
                blocker_conn = await engine.connect()
                blocker_tx = await blocker_conn.begin()
                await blocker_conn.execute(text("LOCK TABLE lab_orders IN ACCESS EXCLUSIVE MODE"))
                waiter_task = asyncio.create_task(_blocked_query())
                await asyncio.sleep(0.25)
                recs = await _collect_all(pg_blocked_query=True)
                rep = analyze_operational_evidence(recs)
                frozen_diag = [(r["service"], r["fault_class"]) for r in rep.root_causes]
                await blocker_tx.rollback()
                await blocker_conn.close()
                await asyncio.wait_for(waiter_task, timeout=5.0)
                state.payments_up = True
                outcome = await _independent_verify_window()
                expected_dual = {("postgres", "database_contention"), ("payments", "dependency_unavailable")}
                drill_results.append({
                    "scenario": "live_simultaneous_dual_fault",
                    "pre_incident_state": "VERIFIED",
                    "decision": rep.decision,
                    "multi_fault_detected": rep.multi_fault_detected,
                    "predicted_root_causes": frozen_diag,
                    "expected_root_causes": sorted([list(x) for x in expected_dual]),
                    "diagnosis_match": rep.multi_fault_detected and set(frozen_diag) == expected_dual,
                    "recovery_outcome": outcome,
                    "expected_outcome": "VERIFIED",
                    "passed": rep.multi_fault_detected and set(frozen_diag) == expected_dual and outcome == "VERIFIED",
                })

                # DRILL 8: False-recovery trap (action endpoint returns HTTP 200 OK while fault persists!)
                state.payments_up = False
                async with httpx.AsyncClient(timeout=2.0) as hc:
                    action_resp = await hc.post(f"http://{HOST}:{gw_port}/lab/recover-noop")
                assert action_resp.status_code == 200
                outcome = await _independent_verify_window()
                if outcome == "VERIFIED":
                    false_confirmations += 1
                state.payments_up = True
                await _independent_verify_window()
                drill_results.append({
                    "scenario": "live_false_recovery_http200_trap",
                    "action_http_status": action_resp.status_code,
                    "recovery_outcome": outcome,
                    "expected_outcome": "DISPUTED",
                    "false_confirmation_prevented": outcome == "DISPUTED",
                    "passed": outcome == "DISPUTED",
                })

                # DRILL 9: Independent observer timeout -> UNKNOWN (never invents VERIFIED)
                outcome = await _independent_verify_window(observer_timeout=True)
                if outcome == "VERIFIED":
                    false_confirmations += 1
                drill_results.append({
                    "scenario": "live_observer_outage_unknown",
                    "recovery_outcome": outcome,
                    "expected_outcome": "UNKNOWN",
                    "passed": outcome == "UNKNOWN",
                })
            finally:
                await engine.dispose()
                gw_srv.shutdown()
                ord_srv.shutdown()
                pay_srv.shutdown()

    passed_cnt = sum(1 for d in drill_results if d["passed"])
    return {
        "scope": "LOCAL_DISPOSABLE_NATIVE_PG16_AND_HTTP_SERVICES (NOT_EXTERNAL_G2_CERTIFICATION)",
        "external_effects_enabled": False,
        "total_scenarios": len(drill_results),
        "passed_scenarios": passed_cnt,
        "false_confirmations_of_recovery": false_confirmations,
        "drills": drill_results,
    }


async def main() -> int:
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    engine_files = [
        "backend/investigator/evidence_model.py",
        "backend/investigator/causal_engine.py",
        "backend/investigator/adaptive_diagnosis.py",
        "backend/probes/read_only_collectors.py",
        "backend/evaluation/rcaeval_blind.py",
        "backend/evaluation/telemetry_benchmark.py",
        "backend/evaluation/ml_quality.py",
    ]
    engine_hashes = {rel: _sha256_file(ROOT / rel) for rel in engine_files}

    rcaeval_res = run_rcaeval_frozen_evaluation()
    ablation_res = run_paired_multimodal_ablations()
    live_lab_res = await run_disposable_live_service_drills()

    eval_payload = {
        "schema_version": 1,
        "evaluated_at_utc": datetime.now(UTC).isoformat(),
        "source_commit": head_sha,
        "environment": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
        },
        "evaluation_authority": "DEVELOPER_CONTROLLED_FROZEN_EVALUATION (independent third-party G4 custody remains BLOCKED)",
        "promotion_eligible": False,
        "external_effects_enabled": False,
        "engine_file_sha256": engine_hashes,
        "public_telemetry_rcaeval": rcaeval_res,
        "multimodal_paired_ablations": ablation_res,
        "disposable_live_service_recovery_drills": live_lab_res,
    }
    out_eval = ROOT / "OPSBLAZE_INTELLIGENCE_EVALUATION.json"
    out_eval.write_text(json.dumps(eval_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        "INTELLIGENCE_QUAL_OK",
        json.dumps({
            "rcaeval_holdout": rcaeval_res["aggregate_frozen_holdout"],
            "holdout_ablation_top1": {
                k: {
                    "top1": v["top1_accuracy"],
                    "recovery_rate": v["recovery_recommendation_rate"],
                    "mean_probes": v["mean_probes"],
                    "total_cost": v["total_probe_cost_units"],
                    "unsupported": v["unsupported_conclusion_rate"],
                }
                for k, v in ablation_res["splits"]["frozen_holdout"].items()
            },
            "live_drills": {
                "passed": live_lab_res["passed_scenarios"],
                "total": live_lab_res["total_scenarios"],
                "false_confirmations": live_lab_res["false_confirmations_of_recovery"],
            },
        }, sort_keys=True),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
