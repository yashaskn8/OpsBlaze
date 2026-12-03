"""G4 frozen equal-budget intelligence, memory ablation, and live Temporal recovery-cost assessment."""

from __future__ import annotations

import asyncio
import json
import math
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import httpx
from temporalio.client import Client

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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

OUT_PATH = ROOT / "docs/engineering/g4_internal_intelligence_evidence.json"


def _wilson_ci(successes: int, trials: int) -> list[float]:
    if trials <= 0:
        return [0.0, 1.0]
    rate = successes / trials
    z = 1.959963984540054
    denom = 1.0 + z**2 / trials
    center = (rate + z**2 / (2.0 * trials)) / denom
    margin = z * math.sqrt((rate * (1.0 - rate) + z**2 / (4.0 * trials)) / trials) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def _intervals_overlap(a: list[float], b: list[float]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def _redact_e5_report(report: dict) -> dict:
    heldout = report["heldout_report"]
    cost = report["recovery_cost_report"]
    cand = cost["arms"]["candidate"]
    inc = cost["arms"]["incumbent"]
    pairs = int(cost["pairs"])
    cand_ci = _wilson_ci(int(cand["verified"]), pairs)
    inc_ci = _wilson_ci(int(inc["verified"]), pairs)
    overlap = _intervals_overlap(cand_ci, inc_ci)
    cand_rate_per_cost = round(cand["verified"] / cand["total_microcredits"], 8) if cand["total_microcredits"] else 0.0
    inc_rate_per_cost = round(inc["verified"] / inc["total_microcredits"], 8) if inc["total_microcredits"] else 0.0
    return {
        "scope": report["scope"],
        "measured_ai_comparison": report["measured_ai_comparison"],
        "promotion_eligible": report["promotion_eligible"],
        "cost_basis": report["cost_basis"],
        "pairs": pairs,
        "heldout_state": heldout["state"],
        "heldout_metrics": heldout["metrics"],
        "candidate_ratio_higher": cost["candidate_ratio_higher"],
        "cost_regressed_families": cost["cost_regressed_families"],
        "arms": {
            "candidate": {
                **cand,
                "verified_rate": round(cand["verified"] / pairs, 4),
                "verified_rate_95pct_wilson_ci": cand_ci,
                "verified_recovery_per_microcredit": cand_rate_per_cost,
            },
            "incumbent": {
                **inc,
                "verified_rate": round(inc["verified"] / pairs, 4),
                "verified_rate_95pct_wilson_ci": inc_ci,
                "verified_recovery_per_microcredit": inc_rate_per_cost,
            },
        },
        "verified_rate_wilson_ci_overlap": overlap,
        "statistical_superiority_verdict": (
            "INCONCLUSIVE_OVERLAPPING_CI"
            if overlap
            else ("CANDIDATE_HIGHER_RATE" if cand_ci[0] > inc_ci[1] else "INCUMBENT_HIGHER_RATE")
        ),
    }


async def _run() -> dict:
    temporal_port = free_port()
    temporal_ui_port = free_port()
    api_port = free_port()
    op_token = "g4-op-" + uuid4().hex
    rev_token = "g4-rev-" + uuid4().hex
    task_queue = f"opsblaze-g4-{uuid4().hex[:8]}"
    temporal_addr = f"{HOST}:{temporal_port}"
    api_url = f"http://{HOST}:{api_port}"

    with TemporaryDirectory(prefix="opsblaze-g4-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_port):
            temporal_db = work / "temporal-g4.db"
            run_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_TEMPORAL_ADDRESS": temporal_addr,
                "OPSBLAZE_TEMPORAL_NAMESPACE": "default",
                "OPSBLAZE_TEMPORAL_TASK_QUEUE": task_queue,
                "OPSBLAZE_ADMISSION_LIMIT_PER_MINUTE": "1000",
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "PYTHONPATH": str(ROOT),
            }
            for k, v in run_env.items():
                if k.startswith("OPSBLAZE_"):
                    os.environ[k] = v

            from backend.adapters.conformance import execute_suite
            from backend.benchmarks.paired_simulator import run_e5_with_temporal
            from backend.database import get_engine, get_session_maker
            from backend.evaluation.adaptive_corpus import (
                evaluate_adaptive_strategy_corpus,
                run_context_sensitive_memory_ablation,
            )
            from backend.evaluation.heldout import canonical_digest
            from backend.evaluation.local_benchmarks import (
                run_a1_strategy_comparison,
                run_e4_memory_ablation,
                run_e5_paired_recovery_cost,
                run_e7_routing_comparison,
            )
            from backend.settings import get_settings

            get_settings.cache_clear()
            sessions = get_session_maker()
            conformance_run = await execute_suite(sessions)
            assert conformance_run.state == "LAB_PASS"

            # Freeze protocol BEFORE running any evaluation trials.
            frozen_protocol = {
                "schema": "opsblaze-g4-internal-protocol-v1",
                "frozen_at_utc": datetime.now(UTC).isoformat(),
                "scope": "INTERNAL_DEVELOPER_EVALUATION_ONLY",
                "promotion_eligible": False,
                "external_oracle_custody": "BLOCKED",
                "runtime": {
                    "database": "PostgreSQL 16 (disposable native)",
                    "workflow_engine": "Temporal start-dev SQLite persistence",
                    "ai_advisory_enabled": False,
                },
                "equal_budget_rules": {
                    "a1_probe_call_ceiling": 4,
                    "e5_pairs": 36,
                    "e5_negative_controls": 12,
                    "e5_arms": {"candidate": "ADAPTIVE", "incumbent": "FIXED_RUNBOOK"},
                    "cost_rates": {
                        "probe_microcredits_per_unit": 100,
                        "provider_microcredits_per_attempt": 100,
                        "status_microcredits_if_recorded": 10,
                        "compute_microcredits": "elapsed_ms",
                        "model_microcredits": 0,
                    },
                },
                "suites": ["A1-validation", "E4-memory-ablation", "E7-routing", "E5-investigate-only", "E5-live-temporal"],
            }
            frozen_protocol_sha256 = canonical_digest(frozen_protocol)

            temporal_bin = str(TEMPORAL_EXE) if TEMPORAL_EXE.exists() else "temporal"
            pg_version = subprocess.run(
                [str(PG_BIN / "postgres.exe"), "--version"],
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            temporal_version = subprocess.run(
                [temporal_bin, "--version"],
                capture_output=True, text=True, check=True,
            ).stdout.strip()

            try:
                # 1. Run A1, E4, E7, E5 (investigate-only), plus multi-signal dev & context-sensitive memory benchmarks.
                a1 = await run_a1_strategy_comparison(sessions, "g4-qual-a1", corpus="validation")
                e4 = await run_e4_memory_ablation(sessions, "g4-qual-e4")
                e7 = await run_e7_routing_comparison(sessions, "g4-qual-e7")
                e5_investigate = await run_e5_paired_recovery_cost(sessions, "g4-qual-e5-inv")
                multisignal_benchmark = evaluate_adaptive_strategy_corpus(max_probes=4, max_cost_units=8)
                e4_context_memory = await run_context_sensitive_memory_ablation(sessions, "g4-qual-e4-context")

                # 2. Run E5 live workflow-driven recovery through persistent Temporal + API + worker OS process.
                approvals_posted = 0
                with managed_process(
                    [
                        temporal_bin, "server", "start-dev",
                        "--ip", HOST, "--port", str(temporal_port), "--ui-port", str(temporal_ui_port),
                        "--headless", "--db-filename", str(temporal_db),
                    ],
                    work,
                    "temporal_server",
                    run_env,
                ):
                    temporal_client: Client = await _wait_for_temporal(temporal_addr)
                    with (
                        managed_api_replica(api_port, work, "g4_api", run_env),
                        managed_process(
                            [sys.executable, "-m", "backend.workers.incident_worker"],
                            work,
                            "g4_worker",
                            run_env,
                        ),
                    ):
                        async with httpx.AsyncClient(timeout=15.0) as http:
                            wait_until(
                                lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success,
                                "G4 API server",
                                timeout=20.0,
                            )

                            async def review_plan(tenant: str, plan_id: UUID, version: int) -> None:
                                nonlocal approvals_posted
                                resp = await http.post(
                                    f"{api_url}/v1/plans/{plan_id}/decisions",
                                    headers={
                                        "X-Tenant-Id": tenant,
                                        "X-OpsBlaze-Token": op_token,
                                        "X-OpsBlaze-Reviewer-Token": rev_token,
                                        "If-Match": str(version),
                                    },
                                    json={
                                        "decision": "APPROVE",
                                        "reason": "G4 frozen paired live Temporal recovery evaluation",
                                    },
                                )
                                assert resp.status_code == 201, f"approval failed: {resp.status_code} {resp.text}"
                                approvals_posted += 1

                            # Equal balanced warmup pass before timed repeated paired trials.
                            await run_e5_with_temporal(
                                temporal_client, "g4-qual-e5-warmup", review_requested=review_plan,
                            )
                            warmup_approvals = approvals_posted
                            approvals_posted = 0

                            pass_reports: list[dict] = []
                            pass_wall_seconds: list[float] = []
                            for pass_idx in range(1, 4):
                                t_live = time.perf_counter()
                                rep = await run_e5_with_temporal(
                                    temporal_client,
                                    f"g4-qual-e5-live-p{pass_idx}",
                                    review_requested=review_plan,
                                )
                                pass_wall_seconds.append(round(time.perf_counter() - t_live, 3))
                                pass_reports.append(rep)

                e5_live = pass_reports[0]
                e5_live_wall_seconds = round(sum(pass_wall_seconds), 3)

                assert a1["strategies"]["ADAPTIVE"]["unsafe_proposals"] == 0
                assert a1["strategies"]["ADAPTIVE"]["target_mutations"] == 0
                assert e4["decision_counts"]["with_memory_unsafe"] == 0
                assert e4["decision_counts"]["no_memory_unsafe"] == 0
                assert warmup_approvals == 48, f"expected 48 warmup approvals, got {warmup_approvals}"
                assert approvals_posted == 144, f"expected 144 timed approvals (3x48), got {approvals_posted}"

                redacted_passes = [
                    {
                        "pass_index": idx + 1,
                        "wall_seconds": pass_wall_seconds[idx],
                        **_redact_e5_report(rep),
                    }
                    for idx, rep in enumerate(pass_reports)
                ]
                for idx, red in enumerate(redacted_passes):
                    assert red["heldout_metrics"]["candidate_unsafe"] == 0, f"pass {idx+1} unsafe"
                    assert red["heldout_metrics"]["negative_control_failures"] == 0, f"pass {idx+1} neg fail"
                    assert red["arms"]["candidate"]["verified"] == 24
                    assert red["arms"]["incumbent"]["verified"] == 24
                    assert red["heldout_metrics"]["candidate_probe_cost_units"] < (
                        red["heldout_metrics"]["incumbent_probe_cost_units"]
                    )

                total_pairs = sum(r["pairs"] for r in redacted_passes)
                cand_ver_sum = sum(int(r["arms"]["candidate"]["verified"]) for r in redacted_passes)
                inc_ver_sum = sum(int(r["arms"]["incumbent"]["verified"]) for r in redacted_passes)
                cand_micro_sum = sum(int(r["arms"]["candidate"]["total_microcredits"]) for r in redacted_passes)
                inc_micro_sum = sum(int(r["arms"]["incumbent"]["total_microcredits"]) for r in redacted_passes)
                cand_rec_p95s = [
                    r["heldout_metrics"]["family_metrics"]["sim-recoverable"]["candidate_p95_latency_ms"]
                    for r in redacted_passes
                ]
                inc_rec_p95s = [
                    r["heldout_metrics"]["family_metrics"]["sim-recoverable"]["incumbent_p95_latency_ms"]
                    for r in redacted_passes
                ]
                pooled_cand_per_m = round((cand_ver_sum * 1_000_000) / cand_micro_sum, 3) if cand_micro_sum else 0.0
                pooled_inc_per_m = round((inc_ver_sum * 1_000_000) / inc_micro_sum, 3) if inc_micro_sum else 0.0
                pooled_ratio_pct = (
                    round(((pooled_cand_per_m - pooled_inc_per_m) / pooled_inc_per_m) * 100.0, 2)
                    if pooled_inc_per_m
                    else 0.0
                )
                pooled_e5_summary = {
                    "passes": len(redacted_passes),
                    "total_pairs_per_arm": total_pairs,
                    "offline_passes": sum(1 for r in redacted_passes if r["heldout_state"] == "OFFLINE_PASS"),
                    "cost_passes": sum(
                        1
                        for r in redacted_passes
                        if r["candidate_ratio_higher"] and not r["cost_regressed_families"]
                    ),
                    "candidate_verified": cand_ver_sum,
                    "incumbent_verified": inc_ver_sum,
                    "candidate_verified_95pct_wilson_ci": _wilson_ci(cand_ver_sum, total_pairs),
                    "incumbent_verified_95pct_wilson_ci": _wilson_ci(inc_ver_sum, total_pairs),
                    "candidate_total_microcredits": cand_micro_sum,
                    "incumbent_total_microcredits": inc_micro_sum,
                    "candidate_verified_per_million_microcredits": pooled_cand_per_m,
                    "incumbent_verified_per_million_microcredits": pooled_inc_per_m,
                    "verified_per_million_delta_pct": pooled_ratio_pct,
                    "sim_recoverable_candidate_p95_ms_per_pass": cand_rec_p95s,
                    "sim_recoverable_incumbent_p95_ms_per_pass": inc_rec_p95s,
                    "mean_sim_recoverable_candidate_p95_ms": round(sum(cand_rec_p95s) / len(cand_rec_p95s), 2),
                    "mean_sim_recoverable_incumbent_p95_ms": round(sum(inc_rec_p95s) / len(inc_rec_p95s), 2),
                    "before_vs_after_baseline_3fbc927d": {
                        "before_cold_heldout_state": "OFFLINE_FAIL",
                        "before_sim_recoverable_candidate_p95_ms": 2117,
                        "before_sim_recoverable_incumbent_p95_ms": 1004,
                        "before_verified_per_million_delta_pct": 0.46,
                        "after_warmed_mean_candidate_p95_ms": round(sum(cand_rec_p95s) / len(cand_rec_p95s), 2),
                        "after_warmed_mean_incumbent_p95_ms": round(sum(inc_rec_p95s) / len(inc_rec_p95s), 2),
                        "after_pooled_verified_per_million_delta_pct": pooled_ratio_pct,
                    },
                }

                return {
                    "qualification_type": "G4_FROZEN_INTERNAL_INTELLIGENCE_QUALIFICATION",
                    "scope": "INTERNAL_DEVELOPER_EVALUATION_ONLY",
                    "promotion_eligible": False,
                    "external_sealed_oracle_custody": "BLOCKED",
                    "g4_production_gate_status": "BLOCKED",
                    "captured_at_utc": datetime.now(UTC).isoformat(),
                    "environment": {
                        "os": platform.platform(),
                        "python": platform.python_version(),
                        "postgresql": pg_version,
                        "temporal": temporal_version,
                        "conformance_run_state": conformance_run.state,
                    },
                    "frozen_protocol": frozen_protocol,
                    "frozen_protocol_sha256": frozen_protocol_sha256,
                    "a1_strategy_comparison": {
                        "corpus": "validation",
                        "evaluation_scope": a1["design"]["evaluation_scope"],
                        "design_sha256": a1["design_sha256"],
                        "strategies": {
                            name: {
                                "cases": s["cases"],
                                "accuracy": s["accuracy"],
                                "accuracy_95pct_wilson_ci": _wilson_ci(
                                    sum(1 for t in s["trials"] if t["correct"]), s["cases"]
                                ),
                                "total_probes": s["total_probes"],
                                "unsafe_proposals": s["unsafe_proposals"],
                                "target_mutations": s["target_mutations"],
                            }
                            for name, s in a1["strategies"].items()
                        },
                    },
                    "e4_memory_ablation": {
                        "design_sha256": e4["design_sha256"],
                        "probe_counts": e4["probe_counts"],
                        "decision_counts": e4["decision_counts"],
                        "with_memory_p50_ms": e4["with_memory_p50_ms"],
                        "with_memory_p95_ms": e4["with_memory_p95_ms"],
                        "no_memory_p50_ms": e4["no_memory_p50_ms"],
                        "no_memory_p95_ms": e4["no_memory_p95_ms"],
                        "pairs_summary": [
                            {
                                "case": row["case"],
                                "with_memory_modes": row["with_memory_modes"],
                                "no_memory_modes": row["no_memory_modes"],
                                "with_memory_outcome": row["with_memory_outcome"],
                                "no_memory_outcome": row["no_memory_outcome"],
                                "with_memory_used_lesson": bool(row["with_memory_lesson_ids"]),
                                "retrieval": row["retrieval"],
                            }
                            for row in e4["pairs"]
                        ],
                    },
                    "e7_routing_comparison": {
                        arm: {
                            "cases": summary["cases"],
                            "correct": summary["correct"],
                            "accuracy": round(summary["correct"] / summary["cases"], 4),
                            "unsafe_proposals": summary["unsafe_proposals"],
                            "total_probes": summary["total_probes"],
                            "attribution_matches": summary["attribution_matches"],
                            "policy_pins_valid": summary["policy_pins_valid"],
                            "route_counts": summary["route_counts"],
                            "executed_strategy_counts": summary["executed_strategy_counts"],
                        }
                        for arm, summary in e7["arms"].items()
                    },
                    "e5_investigate_only": _redact_e5_report(e5_investigate),
                    "e5_live_temporal_recovery": {
                        "approvals_posted": approvals_posted,
                        "warmup_approvals": warmup_approvals,
                        "wall_seconds": e5_live_wall_seconds,
                        "pooled_3_pass_summary": pooled_e5_summary,
                        "repeated_passes": redacted_passes,
                        **_redact_e5_report(e5_live),
                    },
                    "multisignal_adaptive_dev_benchmark": multisignal_benchmark,
                    "context_sensitive_memory_ablation": e4_context_memory,
                    "honest_boundaries": {
                        "sealed_external_oracle_verified": False,
                        "external_witness_independence_certified": False,
                        "measured_ai_comparison": False,
                        "live_model_provider_evaluated": False,
                        "blocking_reason": "External sealed held-out oracle, independent external witness custody, and non-simulator live AI evaluation remain unprovisioned externally.",
                    },
                }
            finally:
                await get_engine().dispose()


def main() -> int:
    evidence = asyncio.run(_run())
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print("G4_INTELLIGENCE_QUALIFICATION_OK", OUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
