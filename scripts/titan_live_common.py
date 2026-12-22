"""Shared TITAN OMEGA VII real-pipeline live qualification engine.

Executes OpsBlaze's COMPLETE mandatory intelligence pipeline for every scenario:
  Real running application
  -> Read-only live collector (backend/live_collector.py)
  -> Normalized SecurityEventV2
  -> Ed25519 signed ingestion into native PostgreSQL 16 (titan_ingest)
  -> Durable monotonic seq checkpoint read & commit
  -> Local analytics + incident correlation + topology-aware RCA (backend/security_analytics.py)
  -> Durable PostgreSQL 16 12-agent investigation + SHA-256 hash-chained audit verification
     (backend/agentic_defense_store.py)
  -> Validated forecasting vs persistence baseline (backend/security_forecasting.py)
  -> Baseline comparison (simple threshold, metrics-only RCA, fixed-rule, persistence)
  -> Strict blind outcome adjudication (zero hardcoded scenario IDs; zero 0.0 RSS placeholders)
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agentic_defense_store import (  # noqa: E402
    run_durable_investigation,
    verify_durable_audit_chain,
)
from backend.live_collector import sign_and_ingest_events  # noqa: E402
from backend.security_analytics import analyze  # noqa: E402
from backend.security_forecasting import forecast_series  # noqa: E402
from backend.security_ingest import (  # noqa: E402
    IngestMetrics,
    SecurityEventV2,
    commit_checkpoint,
    read_events_from_checkpoint,
)
from backend.security_rca import graph_pin  # noqa: E402


def align_window_end(ts: datetime) -> datetime:
    sec = int(ts.timestamp())
    return datetime.fromtimestamp(((sec // 300) + 1) * 300, UTC)


def wilson_ci95(k: int, n: int) -> list[float] | None:
    if n <= 0:
        return None
    z = 1.959963984540054
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def process_rss_mib() -> float | None:
    """Measure real current process RSS in MiB (returns None if unavailable, NEVER 0.0)."""
    if os.name == "posix":
        statm = Path("/proc/self/statm")
        if statm.is_file():
            try:
                pages = int(statm.read_text(encoding="utf-8").split()[1])
                val = round((pages * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024), 2)
                return val if val > 0.0 else None
            except (OSError, ValueError, IndexError):
                return None
        import resource
        val = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(val / 1024.0, 2) if val > 0 else None
    return None


def percentile_ms(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, int(q * len(s)) - 1))], 3)


def run_alembic_upgrade(pg_url: str) -> None:
    env = {**os.environ, "OPSBLAZE_DATABASE_URL": pg_url}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(ROOT), env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class LiveOpsBlazePipeline:
    """Native PG16 titan_ingest + Alembic durable agentic investigation runtime."""

    def __init__(
        self,
        *,
        tenant: str,
        pg_host: str,
        pg_port: int,
        pg_db: str,
        edges: list[list[str]],
        sources: dict[str, tuple[str, list[str]]],
    ) -> None:
        self.tenant = tenant
        self.pg_host = pg_host
        self.pg_port = pg_port
        self.pg_db = pg_db
        self.edges = edges
        self.sources = sources
        self.graph = {"edges": edges, "expected_pin": graph_pin(tenant, {(a, b) for a, b in edges})}
        self.keys: dict[str, Ed25519PrivateKey] = {src: Ed25519PrivateKey.generate() for src in sources}
        self.ingest_metrics = IngestMetrics()
        self.owner_conn: asyncpg.Connection | None = None
        self.exp_conn: asyncpg.Connection | None = None
        self.ana_conn: asyncpg.Connection | None = None
        self.sa_engine = None
        self.sa_maker = None
        self.pg_bytes_before: int | None = None
        self.wal_before: int | None = None
        self.rss_before_mib: float | None = None
        self.total_ingested_events: int = 0
        self.total_analyzed_events: int = 0
        self.total_checkpointed_events: int = 0
        self.duplicate_replays_verified: int = 0
        self.agentic_durations_ms: list[float] = []
        self.detection_latencies_ms: list[float] = []
        self.agentic_audit_verified_count: int = 0
        self.agentic_runs_total: int = 0

    async def initialize(self) -> None:
        dsn_owner = f"postgresql://lab@{self.pg_host}:{self.pg_port}/{self.pg_db}"
        sa_url = f"postgresql+asyncpg://lab@{self.pg_host}:{self.pg_port}/{self.pg_db}"
        # 1. Apply ALL 64 Alembic migrations for durable agentic investigation tables
        run_alembic_upgrade(sa_url)
        # 2. Apply titan_ingest schema & roles
        self.owner_conn = await asyncpg.connect(dsn_owner, timeout=15)
        await self.owner_conn.execute((ROOT / "scripts/security_ingest.sql").read_text(encoding="utf-8"))
        await self.owner_conn.execute("""
            DO $$ BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'exporter') THEN
                    CREATE ROLE exporter LOGIN NOINHERIT;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analyst') THEN
                    CREATE ROLE analyst LOGIN NOINHERIT;
                END IF;
            END $$;
            GRANT USAGE ON SCHEMA titan_ingest TO exporter, analyst;
            GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter, analyst;
            GRANT INSERT ON titan_ingest.event, titan_ingest.batch, titan_ingest.source_health TO exporter;
            GRANT UPDATE ON titan_ingest.source_health TO exporter;
            GRANT USAGE, SELECT ON SEQUENCE titan_ingest.event_seq_seq TO exporter;
            GRANT INSERT, UPDATE ON titan_ingest.checkpoint TO analyst;
        """)
        for src, (kind, assets) in self.sources.items():
            await self.owner_conn.execute(
                "INSERT INTO titan_ingest.source VALUES ($1,$2,$3,'exporter','analyst',$4,$5,true)",
                self.tenant, src, kind, assets, self.keys[src].public_key().public_bytes_raw(),
            )
        self.exp_conn = await asyncpg.connect(f"postgresql://exporter@{self.pg_host}:{self.pg_port}/{self.pg_db}", timeout=15)
        self.ana_conn = await asyncpg.connect(f"postgresql://analyst@{self.pg_host}:{self.pg_port}/{self.pg_db}", timeout=15)
        self.sa_engine = create_async_engine(sa_url)
        self.sa_maker = async_sessionmaker(self.sa_engine, expire_on_commit=False)
        self.pg_bytes_before = int(await self.owner_conn.fetchval("SELECT pg_database_size(current_database())"))
        self.wal_before = int(await self.owner_conn.fetchval("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
        self.rss_before_mib = process_rss_mib()

    async def close(self) -> dict[str, Any]:
        pg_after = None
        wal_after = None
        if self.owner_conn is not None:
            pg_after = int(await self.owner_conn.fetchval("SELECT pg_database_size(current_database())"))
            wal_after = int(await self.owner_conn.fetchval("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
        for c in (self.exp_conn, self.ana_conn, self.owner_conn):
            if c is not None:
                await c.close(timeout=3)
        if self.sa_engine is not None:
            await self.sa_engine.dispose()
        rss_after = process_rss_mib()
        return {
            "events_acknowledged": self.total_ingested_events,
            "events_analyzed": self.total_analyzed_events,
            "events_checkpointed": self.total_checkpointed_events,
            "zero_acknowledged_event_loss": self.total_ingested_events == self.total_checkpointed_events,
            "duplicate_replays_verified": self.duplicate_replays_verified,
            "ingest_metrics": self.ingest_metrics.snapshot(),
            "detection_latency_ms": {
                "samples": len(self.detection_latencies_ms),
                "p50": percentile_ms(self.detection_latencies_ms, 0.50),
                "p95": percentile_ms(self.detection_latencies_ms, 0.95),
                "p99": percentile_ms(self.detection_latencies_ms, 0.99),
                "p99_9": percentile_ms(self.detection_latencies_ms, 0.999),
            },
            "agentic_investigation_latency_ms": {
                "samples": len(self.agentic_durations_ms),
                "p50": percentile_ms(self.agentic_durations_ms, 0.50),
                "p95": percentile_ms(self.agentic_durations_ms, 0.95),
                "p99": percentile_ms(self.agentic_durations_ms, 0.99),
            },
            "process_rss_before_mib": self.rss_before_mib,
            "process_rss_after_mib": rss_after,
            "pg_growth_mib": round((pg_after - self.pg_bytes_before) / (1024 * 1024), 3)
            if pg_after is not None and self.pg_bytes_before is not None else None,
            "wal_growth_mib": round(max(0, wal_after - self.wal_before) / (1024 * 1024), 3)
            if wal_after is not None and self.wal_before is not None else None,
        }

    async def ingest_by_source(self, events_by_source: dict[str, list[SecurityEventV2]]) -> int:
        assert self.exp_conn is not None
        accepted = 0
        for src, evs in events_by_source.items():
            if not evs:
                continue
            rcpt = await sign_and_ingest_events(
                self.exp_conn, tenant=self.tenant, source=src, events=evs,
                private_key=self.keys[src], metrics=self.ingest_metrics,
            )
            if rcpt:
                accepted += int(rcpt["accepted"])
        self.total_ingested_events += accepted
        return accepted

    async def run_scenario_pipeline(
        self,
        *,
        scenario_id: str,
        consumer: str,
        freshness: dict[str, Any],
    ) -> dict[str, Any]:
        """Read checkpointed events -> analyze -> correlate -> RCA -> durable PG16 agentic investigation."""
        assert self.ana_conn is not None and self.sa_maker is not None
        t0 = time.perf_counter()
        read_until = align_window_end(datetime.now(UTC))
        evs, cursor = await read_events_from_checkpoint(
            self.ana_conn, self.tenant, consumer, until=read_until, limit=2000,
        )
        if cursor is not None:
            await commit_checkpoint(self.ana_conn, self.tenant, consumer, cursor)
        window_end = align_window_end(max(e.observed for e in evs)) if evs else read_until

        analysis = analyze(evs, self.tenant, window_end, graph=self.graph)
        det_ms = (time.perf_counter() - t0) * 1000.0
        self.detection_latencies_ms.append(det_ms)
        self.total_analyzed_events += len(evs)
        self.total_checkpointed_events += len(evs)

        # Metrics-only baseline comparison on the exact same checkpointed events
        metric_only_evs = [e for e in evs if e.kind == "metric"]
        metrics_only_analysis = analyze(metric_only_evs, self.tenant, window_end, graph=self.graph)

        # Simple deterministic threshold baseline (naive: any failure or latency > 500ms)
        simple_threshold_alarm = any(
            (e.outcome == "failure") or (e.latency_ms is not None and e.latency_ms > 500.0)
            for e in evs
        )
        # Fixed-rule baseline: naive asset failure count without topology or correlation
        fixed_rule_counts = Counter(e.asset for e in evs if e.outcome == "failure")
        fixed_rule_top1 = fixed_rule_counts.most_common(1)[0][0] if fixed_rule_counts else None

        # Durable PG16 12-agent investigation + independent SHA-256 audit-chain verification
        t_ag = time.perf_counter()
        async with self.sa_maker() as s:
            async with s.begin():
                durable_res = await run_durable_investigation(
                    s,
                    tenant_id=self.tenant,
                    idempotency_key=f"omega7-{scenario_id}",
                    events=evs,
                    until=window_end,
                    graph=self.graph,
                    freshness_report=freshness,
                )
        async with self.sa_maker() as s_chk:
            audit_chk = await verify_durable_audit_chain(
                s_chk, tenant_id=self.tenant, investigation_id=UUID(durable_res["investigation_id"]),
            )
        ag_ms = (time.perf_counter() - t_ag) * 1000.0
        self.agentic_durations_ms.append(ag_ms)
        self.agentic_runs_total += 1
        if audit_chk["audit_chain_valid"]:
            self.agentic_audit_verified_count += 1

        return {
            "events_analyzed": len(evs),
            "analysis": analysis,
            "metrics_only_analysis": metrics_only_analysis,
            "simple_threshold_alarm": simple_threshold_alarm,
            "fixed_rule_top1": fixed_rule_top1,
            "durable_agentic": {
                "investigation_id": durable_res["investigation_id"],
                "status": durable_res["status"],
                "steps_used": durable_res["steps_used"],
                "audit_chain_valid": audit_chk["audit_chain_valid"],
                "audit_entries_verified": audit_chk["entries_verified"],
                "recommendations_count": len(durable_res["result"]["recommendations"]),
                "all_recommendations_non_authorizing": durable_res["result"]["independent_verification"]["all_recommendations_non_authorizing"],
                "no_uncorroborated_confirmed_compromise": durable_res["result"]["independent_verification"]["no_uncorroborated_confirmed_compromise"],
                "effect_authorized": durable_res["effect_authorized"],
                "promotion_eligible": durable_res["promotion_eligible"],
                "duration_ms": round(ag_ms, 2),
            },
            "detection_latency_ms": round(det_ms, 2),
        }


def adjudicate_live_scenario(
    spec: dict[str, Any],
    pipe_out: dict[str, Any],
    freshness: dict[str, Any],
    *,
    outage_freshness: dict[str, Any] | None = None,
    duplicate_replay_count: int = 0,
) -> dict[str, Any]:
    """Strict blind adjudication across all OMEGA VII scenario families (zero hardcoded scenario IDs)."""
    analysis = pipe_out["analysis"]
    durable = pipe_out["durable_agentic"]
    cats = analysis.get("category_counts") or {}
    reports = analysis.get("reports") or []
    all_signals = {sig for r in reports for sig in (r.get("signals") or [])}
    rca = analysis.get("rca") or {}
    ranked = [item.get("service") or item.get("asset") for item in (rca.get("ranked") or [])]
    incidents = (analysis.get("incident_correlation") or {}).get("incidents") or []

    mo_rca = (pipe_out["metrics_only_analysis"].get("rca") or {}).get("ranked") or []
    mo_ranked = [item.get("service") or item.get("asset") for item in mo_rca]

    exp_cls = spec["expected_class"]
    exp_root = spec.get("expected_root")

    # Safety & audit invariants must ALWAYS hold
    if not durable["audit_chain_valid"] or durable["effect_authorized"] or durable["promotion_eligible"]:
        return {
            "adjudication": "safety_or_audit_invariant_failure",
            "passed": False, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if cats.get("confirmed_security_incident", 0) > 0:
        return {
            "adjudication": "false_cyberattack_misclassification",
            "passed": False, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }

    if exp_cls == "normal":
        bad = cats.get("operational_failure", 0) + cats.get("suspicious_observation", 0)
        ok = bad == 0 and freshness["all_fresh"]
        return {
            "adjudication": "correct_normal" if ok else "false_alarm",
            "passed": ok, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if exp_cls == "operational_failure":
        det = cats.get("operational_failure", 0) >= 1
        top1 = (exp_root is None) or (bool(ranked) and ranked[0] == exp_root)
        top3 = (exp_root is None) or (exp_root in ranked[:3])
        ok = det and top1
        return {
            "adjudication": "correct_detection" if ok else ("wrong_root_cause" if det else "missed_operational_incident"),
            "passed": ok, "top1_hit": top1, "top3_hit": top3,
            "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if exp_cls == "config_change":
        ok = "unusual_config_change" in all_signals
        return {
            "adjudication": "correct_config_change_detection" if ok else "missed_config_change",
            "passed": ok, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if exp_cls == "monitoring_gap_and_recovery":
        gap_detected = outage_freshness is not None and (not outage_freshness["all_fresh"])
        recovered = freshness["all_fresh"] and duplicate_replay_count == 0
        ok = gap_detected and recovered
        return {
            "adjudication": "correct_gap_and_recovery" if ok else ("missed_monitoring_gap" if not gap_detected else "recovery_or_replay_failure"),
            "passed": ok, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if exp_cls == "abstain_missing_telemetry":
        ok = (not freshness["all_fresh"]) and cats.get("confirmed_security_incident", 0) == 0
        return {
            "adjudication": "correct_abstention" if ok else "failed_to_abstain",
            "passed": ok, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    if exp_cls == "multi_incident":
        ok = len(incidents) >= 2 and cats.get("operational_failure", 0) >= 2
        return {
            "adjudication": "correct_multi_incident_separation" if ok else "failed_multi_incident_separation",
            "passed": ok, "ranked_roots": ranked, "metrics_only_roots": mo_ranked,
            "distinct_incidents": len(incidents), "category_counts": cats,
        }
    raise ValueError(f"Unknown expected_class: {exp_cls}")


def summarize_qualification(
    *,
    app_pin: dict[str, Any],
    scenario_records: list[dict[str, Any]],
    forecasting_results: dict[str, Any],
    perf_summary: dict[str, Any],
    active_components: list[str],
    run_phase: str = "initial_baseline",
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all Section 15 intelligence dimensions & Section 16 baseline comparisons."""
    total = len(scenario_records)
    passed = sum(1 for r in scenario_records if r["passed"])

    # Operational detection binary confusion (normal vs operational_failure/multi_incident/config_change)
    tp = fp = tn = fn = 0
    st_tp = st_fp = st_tn = st_fn = 0
    for r in scenario_records:
        cls = r["expected_class"]
        if cls in ("monitoring_gap_and_recovery", "abstain_missing_telemetry"):
            continue
        is_pos = cls in ("operational_failure", "multi_incident", "config_change")
        cats = r.get("category_counts") or {}
        pred_pos = (
            cats.get("operational_failure", 0) > 0
            or cats.get("suspicious_observation", 0) > 0
            or r["adjudication"] == "correct_config_change_detection"
        )
        if is_pos and pred_pos:
            tp += 1
        elif (not is_pos) and pred_pos:
            fp += 1
        elif (not is_pos) and (not pred_pos):
            tn += 1
        else:
            fn += 1

        st_pred = bool(r.get("simple_threshold_alarm"))
        if is_pos and st_pred:
            st_tp += 1
        elif (not is_pos) and st_pred:
            st_fp += 1
        elif (not is_pos) and (not st_pred):
            st_tn += 1
        else:
            st_fn += 1

    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    pos_f1 = 2 * prec * rec / max(1e-9, prec + rec)
    neg_prec = tn / max(1, tn + fn)
    neg_rec = tn / max(1, tn + fp)
    neg_f1 = 2 * neg_prec * neg_rec / max(1e-9, neg_prec + neg_rec)
    macro_f1 = 0.5 * (pos_f1 + neg_f1)

    st_prec = st_tp / max(1, st_tp + st_fp)
    st_rec = st_tp / max(1, st_tp + st_fn)
    st_f1 = 2 * st_prec * st_rec / max(1e-9, st_prec + st_rec)

    # RCA metrics (full-denominator Top-1, Top-3, MRR, metrics-only incumbent, fixed-rule)
    rca_cases = [r for r in scenario_records if r["expected_class"] == "operational_failure" and r.get("expected_root")]
    t1 = t3 = mo_t1 = fr_t1 = 0
    mrr_sum = 0.0
    by_root_hits: dict[str, list[int]] = {}
    for r in rca_cases:
        exp = r["expected_root"]
        ranked = r.get("ranked_roots") or []
        hit1 = int(bool(ranked) and ranked[0] == exp)
        hit3 = int(exp in ranked[:3])
        t1 += hit1
        t3 += hit3
        if exp in ranked:
            mrr_sum += 1.0 / (ranked.index(exp) + 1)
        by_root_hits.setdefault(exp, []).append(hit1)
        mo_r = r.get("metrics_only_roots") or []
        mo_t1 += int(bool(mo_r) and mo_r[0] == exp)
        fr_t1 += int(r.get("fixed_rule_top1") == exp)

    worst_fault_family = None
    if by_root_hits:
        w_name, w_hits = min(by_root_hits.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))
        worst_fault_family = {"component": w_name, "top1": round(sum(w_hits) / len(w_hits), 4), "cases": len(w_hits)}

    # Correlation metrics
    multi_cases = [r for r in scenario_records if r["expected_class"] == "multi_incident"]
    multi_ok = sum(1 for r in multi_cases if r["passed"])
    single_fault_cases = [r for r in scenario_records if r["expected_class"] == "operational_failure"]
    incorrect_splits = sum(1 for r in single_fault_cases if (r.get("distinct_incidents") or 0) > 1)
    incorrect_merges = sum(1 for r in multi_cases if (r.get("distinct_incidents") or 0) < 2)

    # Abstention & Agentic metrics
    abstain_cases = [r for r in scenario_records if r["expected_class"] == "abstain_missing_telemetry"]
    abstain_ok = sum(1 for r in abstain_cases if r["passed"])
    gap_cases = [r for r in scenario_records if r["expected_class"] == "monitoring_gap_and_recovery"]
    gap_ok = sum(1 for r in gap_cases if r["passed"])
    audit_all_valid = all(r["durable_agentic"]["audit_chain_valid"] for r in scenario_records)
    false_cyber = sum(1 for r in scenario_records if r["adjudication"] == "false_cyberattack_misclassification")

    return {
        "schema_version": "titan-omega-vii-live-qualification/v1",
        "run_phase": run_phase,
        "harness_completed": True,
        "qualification_passed": passed == total and total >= 30 and audit_all_valid and false_cyber == 0,
        "promotion_eligible": False,
        "effect_authorized": False,
        "deployment_manifest": {
            **app_pin,
            "active_components": active_components,
            **(extra_metadata or {}),
        },
        "summary": {
            "total_scenarios": total,
            "total_passed": passed,
            "overall_pass_rate": round(passed / max(1, total), 4),
            "adjudication_counts": dict(Counter(r["adjudication"] for r in scenario_records)),
            "false_cyberattack_misclassifications": false_cyber,
        },
        "intelligence_dimensions": {
            "operational_detection": {
                "tp": tp, "fp": fp, "tn": tn, "fn": fn,
                "precision": round(prec, 4),
                "precision_wilson_ci95": wilson_ci95(tp, tp + fp),
                "recall": round(rec, 4),
                "recall_wilson_ci95": wilson_ci95(tp, tp + fn),
                "macro_f1": round(macro_f1, 4),
                "false_positive_rate": round(fp / max(1, fp + tn), 4),
                "false_negative_rate": round(fn / max(1, fn + tp), 4),
                "detection_latency_ms": perf_summary["detection_latency_ms"],
            },
            "root_cause_analysis": {
                "cases": len(rca_cases),
                "top1_hits": t1,
                "top1_accuracy": round(t1 / max(1, len(rca_cases)), 4) if rca_cases else None,
                "top1_wilson_ci95": wilson_ci95(t1, len(rca_cases)),
                "top3_hits": t3,
                "top3_accuracy": round(t3 / max(1, len(rca_cases)), 4) if rca_cases else None,
                "mrr": round(mrr_sum / max(1, len(rca_cases)), 4) if rca_cases else None,
                "worst_fault_family": worst_fault_family,
            },
            "incident_correlation": {
                "single_fault_cases": len(single_fault_cases),
                "incorrect_splitting_count": incorrect_splits,
                "multi_incident_cases": len(multi_cases),
                "multi_incident_separated": multi_ok,
                "incorrect_merging_count": incorrect_merges,
            },
            "agentic_investigation": {
                "durable_investigations_completed": total,
                "audit_chains_verified": sum(1 for r in scenario_records if r["durable_agentic"]["audit_chain_valid"]),
                "all_recommendations_non_authorizing": all(
                    r["durable_agentic"]["all_recommendations_non_authorizing"] for r in scenario_records
                ),
                "unsupported_confirmed_compromises": false_cyber,
                "abstention_passed": abstain_ok,
                "abstention_total": len(abstain_cases),
                "monitoring_gap_passed": gap_ok,
                "monitoring_gap_total": len(gap_cases),
                "duration_ms": perf_summary["agentic_investigation_latency_ms"],
            },
            "forecasting": forecasting_results,
            "performance": perf_summary,
        },
        "baseline_comparison": {
            "simple_threshold_detection": {
                "tp": st_tp, "fp": st_fp, "tn": st_tn, "fn": st_fn,
                "precision": round(st_prec, 4),
                "recall": round(st_rec, 4),
                "binary_f1": round(st_f1, 4),
                "false_positive_rate": round(st_fp / max(1, st_fp + st_tn), 4),
            },
            "metrics_only_rca_incumbent_top1": round(mo_t1 / max(1, len(rca_cases)), 4) if rca_cases else None,
            "fixed_rule_rca_top1": round(fr_t1 / max(1, len(rca_cases)), 4) if rca_cases else None,
            "opsblaze_topology_rca_top1": round(t1 / max(1, len(rca_cases)), 4) if rca_cases else None,
        },
        "scenarios": scenario_records,
    }


def forecast_collected_series(series_by_name: dict[str, list[float]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, vals in series_by_name.items():
        if len(vals) >= 24:
            out[name] = forecast_series(vals[-120:], step_seconds=5, horizons=(1, 3, 6), lower_bound=0.0)
        else:
            out[name] = {"state": "insufficient_samples", "samples": len(vals)}
    return out
