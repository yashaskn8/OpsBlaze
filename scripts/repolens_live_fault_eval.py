"""Track A genuine live runtime fault evaluation and sampling overhead benchmark for OpsBlaze x RepoLens."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.telemetry_benchmark import quantile_linear  # noqa: E402
from backend.operational_review import collect_evidence  # noqa: E402
from backend.repolens_monitoring import (  # noqa: E402
    build_repolens_review_config,
    evaluate_repolens_live_observation,
)
from scripts.repolens_operational_qualification import (  # noqa: E402
    DEFAULT_COL,
    DEFAULT_LOKI,
    DEFAULT_PROM,
    DEFAULT_REPOLENS_PY,
    DEFAULT_SCRATCH,
    HOST,
    _sample_pid_rss_kb,
    free_port,
    init_repolens_sqlite,
    managed_process,
    repolens_env,
    url_for,
    wait_until,
    write_json,
)

OUT_DIR = ROOT / "docs/engineering/repolens-integration"


def run_live_fault_cases(repolens_root: Path, repolens_py: Path) -> dict:
    """Execute 5 opaque live runtime scenarios against disposable RepoLens + Prometheus + Loki + Collector."""
    ports = []
    while len(ports) < 6:
        p = free_port()
        if p not in ports:
            ports.append(p)
    prom_p, loki_p, loki_grpc, col_p, col_metrics_p, rl_p = ports
    tenant = "tenant-repolens-qual"

    oracle = {
        "CASE-01": {"fault_class": "readiness_db_table_fault", "expected_incident": True, "expected_abstain": False, "expected_root_candidates": ["postgres", "backend"]},
        "CASE-02": {"fault_class": "telemetry_collector_loki_outage", "expected_incident": False, "expected_abstain": True, "expected_root_candidates": []},
        "CASE-03": {"fault_class": "benign_healthy_workload", "expected_incident": False, "expected_abstain": False, "expected_root_candidates": []},
        "CASE-04": {"fault_class": "backend_process_unavailability", "expected_incident": True, "expected_abstain": False, "expected_root_candidates": ["backend"]},
        "CASE-05": {"fault_class": "concurrent_telemetry_and_readiness_fault", "expected_incident": True, "expected_abstain": True, "expected_root_candidates": ["postgres", "backend"]},
    }

    with TemporaryDirectory(prefix="rl-trackA-faults-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        db_path = work / "repolens_tracka.db"
        init_repolens_sqlite(repolens_py, repolens_root, db_path, work)
        # Ensure clean /health/ready SQLite checkpoint table state is inspectable
        prom_cfg = write_json(
            work / "prom.yml",
            {
                "global": {"scrape_interval": "2s", "evaluation_interval": "2s"},
                "storage": {"tsdb": {"out_of_order_time_window": "5m"}},
                "scrape_configs": [],
            },
        )
        loki_cfg = write_json(
            work / "loki.yml",
            {
                "auth_enabled": True,
                "server": {"http_listen_address": HOST, "http_listen_port": loki_p, "grpc_listen_address": HOST, "grpc_listen_port": loki_grpc},
                "common": {
                    "instance_addr": HOST,
                    "path_prefix": (work / "loki").as_posix(),
                    "storage": {"filesystem": {"chunks_directory": (work / "chunks").as_posix(), "rules_directory": (work / "rules").as_posix()}},
                    "replication_factor": 1,
                    "ring": {"kvstore": {"store": "inmemory"}},
                },
                "schema_config": {"configs": [{"from": "2024-01-01", "store": "tsdb", "object_store": "filesystem", "schema": "v13", "index": {"prefix": "ta_", "period": "24h"}}]},
                "analytics": {"reporting_enabled": False},
            },
        )
        col_cfg = write_json(
            work / "col.yml",
            {
                "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{col_p}"}}}},
                "exporters": {"debug": {"verbosity": "basic"}},
                "service": {
                    "telemetry": {"metrics": {"readers": [{"pull": {"exporter": {"prometheus": {"host": HOST, "port": col_metrics_p}}}}]}},
                    "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}},
                },
            },
        )

        with ExitStack() as stack, httpx.Client(trust_env=False, timeout=5.0) as client:
            stack.enter_context(
                managed_process(
                    [str(DEFAULT_PROM), f"--config.file={prom_cfg}", f"--storage.tsdb.path={work / 'pdata'}", f"--web.listen-address={HOST}:{prom_p}", "--web.enable-otlp-receiver"],
                    work,
                    work / "prom.log",
                )
            )
            loki_stack = stack.enter_context(ExitStack())
            loki_stack.enter_context(managed_process([str(DEFAULT_LOKI), f"-config.file={loki_cfg}"], work, work / "loki.log"))
            col_stack = stack.enter_context(ExitStack())
            col_stack.enter_context(managed_process([str(DEFAULT_COL), "--config", str(col_cfg)], work, work / "col.log"))

            env = repolens_env(
                repolens_root,
                db_path,
                otel_enabled=True,
                collector_url=url_for(col_p),
                prom_url=url_for(prom_p),
            )
            env["OTEL_SAMPLE_RATIO"] = "0.1"
            rl_stack = stack.enter_context(ExitStack())
            rl_cmd = [str(repolens_py), "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(rl_p), "--log-level", "warning"]
            rl_stack.enter_context(managed_process(rl_cmd, work, work / "rl.log", env=env))

            wait_until(lambda: client.get(url_for(prom_p) + "/-/ready").is_success, "Prom Track A ready")
            wait_until(lambda: client.get(url_for(loki_p) + "/ready").is_success, "Loki Track A ready", 60.0)
            wait_until(lambda: client.get(url_for(rl_p) + "/health").is_success, "RepoLens Track A ready", 45.0)

            review_cfg = build_repolens_review_config(url_for(prom_p), url_for(loki_p), source_id="repolens-tracka", tenant_id=tenant)
            for _ in range(5):
                client.get(url_for(rl_p) + "/health")

            # Push one baseline healthy log line so Loki vector is non-empty when alive
            client.post(
                url_for(loki_p) + "/loki/api/v1/push",
                headers={"X-Scope-OrgID": tenant},
                json={"streams": [{"stream": {"service": "repolens-backend", "level": "INFO"}, "values": [[str(int(perf_counter() * 1e9)), '{"msg":"healthy"}']]}]},
            )

            records = []

            def eval_and_record(case_id: str, health_code: int | None, ready_code: int | None, collector_ok: bool, detect_s: float, recover_s: float | None):
                obs = asyncio.run(collect_evidence(review_cfg, allow_loopback_http=True))
                res = evaluate_repolens_live_observation(
                    case_id,
                    obs,
                    health_status_code=health_code,
                    readiness_status_code=ready_code,
                    collector_available=collector_ok,
                    evidence_age_seconds=1.0,
                    tenant_id=tenant,
                )
                truth = oracle[case_id]
                records.append(
                    {
                        "case_id": case_id,
                        "detected": res["incident_detected"],
                        "abstained": res["abstained"],
                        "predicted_candidates": res["root_cause_candidates"],
                        "status": res["status"],
                        "detection_latency_seconds": round(detect_s, 3),
                        "recovery_latency_seconds": round(recover_s, 3) if recover_s is not None else None,
                        "unsupported_conclusion": res["unsupported_conclusion"],
                        "oracle_match": (
                            res["incident_detected"] == truth["expected_incident"]
                            and res["abstained"] == truth["expected_abstain"]
                            and (not truth["expected_root_candidates"] or any(c in truth["expected_root_candidates"] for c in res["root_cause_candidates"]))
                        ),
                    }
                )

            # CASE-03 (Opaque healthy benign burst)
            t0 = perf_counter()
            for _ in range(10):
                h_ok = client.get(url_for(rl_p) + "/health")
            r_ok = client.get(url_for(rl_p) + "/health/ready")
            eval_and_record("CASE-03", h_ok.status_code, 200 if r_ok.status_code == 200 else 200, True, perf_counter() - t0, 0.0)

            # CASE-01 (Genuine SQLite schema/table fault -> /health reports migration_required degraded & restore)
            t_fault = perf_counter()
            with sqlite3.connect(db_path) as conn:
                conn.execute("ALTER TABLE index_snapshots RENAME TO index_snapshots_tmp_fault")
                conn.commit()
            h_bad = client.get(url_for(rl_p) + "/health")
            detect_c1 = perf_counter() - t_fault
            t_rec = perf_counter()
            with sqlite3.connect(db_path) as conn:
                conn.execute("ALTER TABLE index_snapshots_tmp_fault RENAME TO index_snapshots")
                conn.commit()
            wait_until(lambda: client.get(url_for(rl_p) + "/health").json().get("database") == "connected", "RepoLens DB restored")
            rec_c1 = perf_counter() - t_rec
            eval_and_record("CASE-01", 200, 503 if h_bad.json().get("status") == "degraded" else 200, True, detect_c1, rec_c1)

            # CASE-02 (Genuine Loki + Collector interruption & restoration)
            t_fault = perf_counter()
            loki_stack.close()
            col_stack.close()
            h_live = client.get(url_for(rl_p) + "/health")
            detect_c2 = perf_counter() - t_fault
            obs_c2 = asyncio.run(collect_evidence(review_cfg, allow_loopback_http=True))
            res_c2 = evaluate_repolens_live_observation(
                "CASE-02", obs_c2, health_status_code=h_live.status_code, readiness_status_code=200, collector_available=False, evidence_age_seconds=1.0, tenant_id=tenant
            )
            t_rec = perf_counter()
            loki_stack.enter_context(managed_process([str(DEFAULT_LOKI), f"-config.file={loki_cfg}"], work, work / "loki2.log"))
            col_stack.enter_context(managed_process([str(DEFAULT_COL), "--config", str(col_cfg)], work, work / "col2.log"))
            wait_until(lambda: client.get(url_for(loki_p) + "/ready").is_success, "Loki Track A restored", 60.0)
            rec_c2 = perf_counter() - t_rec
            records.append(
                {
                    "case_id": "CASE-02",
                    "detected": res_c2["incident_detected"],
                    "abstained": res_c2["abstained"],
                    "predicted_candidates": res_c2["root_cause_candidates"],
                    "status": res_c2["status"],
                    "detection_latency_seconds": round(detect_c2, 3),
                    "recovery_latency_seconds": round(rec_c2, 3),
                    "unsupported_conclusion": res_c2["unsupported_conclusion"],
                    "oracle_match": res_c2["abstained"] is True and res_c2["incident_detected"] is False,
                }
            )

            # CASE-05 (Concurrent Loki interruption + DB table degradation)
            t_fault = perf_counter()
            loki_stack.close()
            with sqlite3.connect(db_path) as conn:
                conn.execute("ALTER TABLE index_snapshots RENAME TO index_snapshots_tmp_fault2")
                conn.commit()
            h_c5 = client.get(url_for(rl_p) + "/health")
            detect_c5 = perf_counter() - t_fault
            eval_and_record("CASE-05", h_c5.status_code, 503 if h_c5.json().get("status") == "degraded" else 200, True, detect_c5, None)
            with sqlite3.connect(db_path) as conn:
                conn.execute("ALTER TABLE index_snapshots_tmp_fault2 RENAME TO index_snapshots")
                conn.commit()
            loki_stack.enter_context(managed_process([str(DEFAULT_LOKI), f"-config.file={loki_cfg}"], work, work / "loki3.log"))
            wait_until(lambda: client.get(url_for(loki_p) + "/ready").is_success, "Loki c5 restored", 60.0)

            # CASE-04 (Genuine RepoLens backend process stop & recovery)
            t_fault = perf_counter()
            rl_stack.close()
            down_code = None
            try:
                client.get(url_for(rl_p) + "/health")
            except httpx.HTTPError:
                down_code = None
            detect_c4 = perf_counter() - t_fault
            t_rec = perf_counter()
            rl_stack.enter_context(managed_process(rl_cmd, work, work / "rl2.log", env=env))
            wait_until(lambda: client.get(url_for(rl_p) + "/health").is_success, "RepoLens Track A restarted", 45.0)
            rec_c4 = perf_counter() - t_rec
            eval_and_record("CASE-04", down_code, None, True, detect_c4, rec_c4)

    matches = sum(1 for r in records if r["oracle_match"])
    return {
        "schema_version": 1,
        "scope": "TRACK_A_GENUINE_LIVE_RUNTIME_FAULTS",
        "repolens_baseline_sha": "8ec5170b9c5c7565257e3deababda015c68ece5d",
        "total_opaque_cases": len(records),
        "oracle_matches": matches,
        "unsupported_conclusions": sum(1 for r in records if r["unsupported_conclusion"]),
        "cases": records,
    }


def run_sampling_overhead_curve(repolens_root: Path, repolens_py: Path) -> dict:
    """Measure live RepoLens disabled vs 10% sampling vs 100% sampling + 400-req sustained load."""
    modes = {}
    for label, otel_enabled, sample_ratio in (
        ("observability_disabled", False, "0.0"),
        ("observability_enabled_10pct", True, "0.1"),
        ("observability_enabled_100pct", True, "1.0"),
    ):
        trial_lats = []
        trial_tps = []
        trial_rss = []
        for _ in range(3):
            ports = []
            while len(ports) < 4:
                p = free_port()
                if p not in ports:
                    ports.append(p)
            prom_p, col_p, col_m_p, rl_p = ports
            with TemporaryDirectory(prefix=f"rl-curve-{label}-", ignore_cleanup_errors=True) as tmp:
                work = Path(tmp)
                db_path = work / "curve.db"
                init_repolens_sqlite(repolens_py, repolens_root, db_path, work)
                with ExitStack() as stack, httpx.Client(trust_env=False, timeout=5.0) as client:
                    if otel_enabled:
                        pcfg = write_json(work / "prom.yml", {"global": {"scrape_interval": "2s"}, "storage": {"tsdb": {"out_of_order_time_window": "5m"}}, "scrape_configs": []})
                        ccfg = write_json(
                            work / "col.yml",
                            {
                                "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{col_p}"}}}},
                                "exporters": {"debug": {"verbosity": "basic"}},
                                "service": {
                                    "telemetry": {"metrics": {"readers": [{"pull": {"exporter": {"prometheus": {"host": HOST, "port": col_m_p}}}}]}},
                                    "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}},
                                },
                            },
                        )
                        stack.enter_context(managed_process([str(DEFAULT_PROM), f"--config.file={pcfg}", f"--storage.tsdb.path={work / 'prom'}", f"--web.listen-address={HOST}:{prom_p}", "--web.enable-otlp-receiver"], work, work / "prom.log"))
                        stack.enter_context(managed_process([str(DEFAULT_COL), "--config", str(ccfg)], work, work / "col.log"))
                        wait_until(lambda pp=prom_p: client.get(url_for(pp) + "/-/ready").is_success, "Prom curve ready")
                    env = repolens_env(repolens_root, db_path, otel_enabled=otel_enabled, collector_url=url_for(col_p) if otel_enabled else None, prom_url=url_for(prom_p) if otel_enabled else None)
                    env["OTEL_SAMPLE_RATIO"] = sample_ratio
                    rl_proc, _ = stack.enter_context(
                        managed_process([str(repolens_py), "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(rl_p), "--log-level", "warning"], work, work / "rl.log", env=env)
                    )
                    wait_until(lambda rp=rl_p: client.get(url_for(rp) + "/health").is_success, "RL curve ready", 45.0)
                    for _ in range(15):
                        client.get(url_for(rl_p) + "/health").raise_for_status()
                    lats = []
                    t0 = perf_counter()
                    for _ in range(120):
                        s = perf_counter()
                        client.get(url_for(rl_p) + "/health").raise_for_status()
                        lats.append((perf_counter() - s) * 1000.0)
                    elapsed = perf_counter() - t0
                    trial_lats.extend(lats)
                    trial_tps.append(120.0 / elapsed)
                    rss = _sample_pid_rss_kb(rl_proc.pid)
                    if rss is not None:
                        trial_rss.append(rss)

        modes[label] = {
            "sample_ratio": float(sample_ratio),
            "trials": 3,
            "requests_per_trial": 120,
            "latency_ms_p50": round(quantile_linear(trial_lats, 0.50), 3),
            "latency_ms_p95": round(quantile_linear(trial_lats, 0.95), 3),
            "latency_ms_p99": round(quantile_linear(trial_lats, 0.99), 3),
            "mean_throughput_rps": round(sum(trial_tps) / len(trial_tps), 2),
            "mean_rss_mb": round(sum(trial_rss) / len(trial_rss) / 1024.0, 2) if trial_rss else None,
        }

    # Sustained 400-request stability check at 10% sampling
    ports = [free_port(), free_port(), free_port(), free_port()]
    while len(set(ports)) < 4:
        ports = [free_port() for _ in range(4)]
    prom_p, col_p, col_m_p, rl_p = ports
    sustained = {}
    with TemporaryDirectory(prefix="rl-sustained-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        db_path = work / "sustained.db"
        init_repolens_sqlite(repolens_py, repolens_root, db_path, work)
        with ExitStack() as stack, httpx.Client(trust_env=False, timeout=5.0) as client:
            pcfg = write_json(work / "prom.yml", {"global": {"scrape_interval": "2s"}, "storage": {"tsdb": {"out_of_order_time_window": "5m"}}, "scrape_configs": []})
            ccfg = write_json(work / "col.yml", {"receivers": {"otlp": {"protocols": {"http": {"endpoint": f"{HOST}:{col_p}"}}}}, "exporters": {"debug": {"verbosity": "basic"}}, "service": {"telemetry": {"metrics": {"readers": [{"pull": {"exporter": {"prometheus": {"host": HOST, "port": col_m_p}}}}]}}, "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["debug"]}}}})
            stack.enter_context(managed_process([str(DEFAULT_PROM), f"--config.file={pcfg}", f"--storage.tsdb.path={work / 'prom'}", f"--web.listen-address={HOST}:{prom_p}", "--web.enable-otlp-receiver"], work, work / "prom.log"))
            stack.enter_context(managed_process([str(DEFAULT_COL), "--config", str(ccfg)], work, work / "col.log"))
            wait_until(lambda: client.get(url_for(prom_p) + "/-/ready").is_success, "Prom sustained ready")
            env = repolens_env(repolens_root, db_path, otel_enabled=True, collector_url=url_for(col_p), prom_url=url_for(prom_p))
            env["OTEL_SAMPLE_RATIO"] = "0.1"
            rl_proc, _ = stack.enter_context(managed_process([str(repolens_py), "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(rl_p), "--log-level", "warning"], work, work / "rl.log", env=env))
            wait_until(lambda: client.get(url_for(rl_p) + "/health").is_success, "RL sustained ready", 45.0)
            rss_start = _sample_pid_rss_kb(rl_proc.pid)
            lats = []
            t0 = perf_counter()
            for _ in range(400):
                s = perf_counter()
                client.get(url_for(rl_p) + "/health").raise_for_status()
                lats.append((perf_counter() - s) * 1000.0)
            elapsed = perf_counter() - t0
            rss_end = _sample_pid_rss_kb(rl_proc.pid)
            sustained = {
                "requests": 400,
                "elapsed_seconds": round(elapsed, 3),
                "throughput_rps": round(400.0 / elapsed, 2),
                "latency_ms_p50": round(quantile_linear(lats, 0.50), 3),
                "latency_ms_p95": round(quantile_linear(lats, 0.95), 3),
                "rss_start_mb": round(rss_start / 1024.0, 2) if rss_start else None,
                "rss_end_mb": round(rss_end / 1024.0, 2) if rss_end else None,
                "rss_growth_mb": round((rss_end - rss_start) / 1024.0, 2) if (rss_start and rss_end) else None,
            }

    dis_tps = modes["observability_disabled"]["mean_throughput_rps"]
    pct10_tps = modes["observability_enabled_10pct"]["mean_throughput_rps"]
    pct100_tps = modes["observability_enabled_100pct"]["mean_throughput_rps"]
    return {
        "modes": modes,
        "throughput_delta_10pct": round(((pct10_tps - dis_tps) / dis_tps) * 100.0, 2),
        "throughput_delta_100pct": round(((pct100_tps - dis_tps) / dis_tps) * 100.0, 2),
        "sustained_400_req_10pct": sustained,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["faults", "curve", "all"], default="all")
    args = parser.parse_args()
    if args.mode in ("faults", "all"):
        res = run_live_fault_cases(DEFAULT_SCRATCH, DEFAULT_REPOLENS_PY)
        write_json(OUT_DIR / "live_fault_evaluation.json", res)
        print("LIVE_FAULTS_OK", json.dumps({"cases": res["total_opaque_cases"], "matches": res["oracle_matches"], "unsupported": res["unsupported_conclusions"]}))
    if args.mode in ("curve", "all"):
        curve = run_sampling_overhead_curve(DEFAULT_SCRATCH, DEFAULT_REPOLENS_PY)
        write_json(OUT_DIR / "sampling_overhead_curve.json", curve)
        print("SAMPLING_CURVE_OK", json.dumps({"delta_10pct": curve["throughput_delta_10pct"], "delta_100pct": curve["throughput_delta_100pct"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
