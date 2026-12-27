"""Offline fault-invariance check on the original fixed banking fixtures.

A retired source's buffered records, or records with a future observation
time, must not change the diagnostic decision on current trusted input.
"""

import argparse
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)


def measure(deadline_seconds: float = 15):
    tenant = "bank-sandbox-tenant"
    until = datetime(2026, 12, 26, 12, tzinfo=UTC)
    fixtures = build_banking_qualification_fixtures(tenant=tenant, until=until)
    # Include every primary observation, before looking at scores. No tuning.
    buffer = [ev for fx in fixtures for ev in fx.events]
    graph = banking_pinned_graph(tenant)
    variants = {
        "clean": [],
        "retired_source": [
            ev.model_copy(
                update={"source": "retired_monitor", "event_id": f"retired-{n}"}
            )
            for n, ev in enumerate(buffer)
        ],
        "future_clock": [
            ev.model_copy(
                update={
                    "event_id": f"future-{n}",
                    "observed": until + timedelta(minutes=5),
                }
            )
            for n, ev in enumerate(buffer)
        ],
    }
    cases = []
    scores = {}
    for variant, extra in variants.items():
        counts = Counter()
        for fx in fixtures:
            try:
                result = AgenticDefenseControlPlane().investigate_omega_x(
                    tenant=tenant,
                    until=until,
                    investigation_id=f"inv-{fx.scenario_id}",
                    events=fx.events + extra,
                    graph=graph,
                    api_observations=fx.api_observations,
                    data_observations=fx.data_observations,
                    financial_transactions=fx.financial_transactions,
                    cloud_configs=fx.cloud_configs,
                    service_accounts=fx.service_accounts,
                    freshness_report=fx.freshness_report,
                    asset_criticality=BANKING_ASSET_CRITICALITY,
                    revoked_sources={"retired_monitor"},
                    budget=ExecutionBudget(
                        max_concurrency=2,
                        max_steps=64,
                        deadline_seconds=deadline_seconds,
                    ),
                )
            except (ValueError, RuntimeError) as exc:
                counts["unavailable"] += 1
                cases.append(
                    {
                        "variant": variant,
                        "id": fx.scenario_id,
                        "outcome": "unavailable",
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:160],
                    }
                )
                continue
            obs = (
                result["triage"]["category_counts"].get("suspicious_observation", 0) > 0
            )
            expected = fx.expected_suspicious_detected
            label = ("tp" if obs else "fn") if expected else ("fp" if obs else "tn")
            counts[label] += 1
            cases.append(
                {
                    "variant": variant,
                    "id": fx.scenario_id,
                    "predicted_suspicious": obs,
                    "expected_suspicious": bool(expected),
                    "outcome": label,
                    "effect_authorized": result["effect_authorized"],
                    "promoted": result["promotion_eligible"],
                }
            )
        scores[variant] = {
            k: counts[k] for k in ("tp", "fp", "tn", "fn", "unavailable")
        }
    return {
        "scope": "14 EXPOSED synthetic banking fixtures; two controlled buffer faults, not observed field error rates, unseen compromise or clean detection gains.",
        "fault_construction": "All original normalized fixture events cloned as retired-source or future-only records; no external tool or infrastructure effects.",
        "buffer_size": len(buffer),
        "deadline_seconds": deadline_seconds,
        "cases": cases,
        "confusion_by_variant": scores,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--deadline-seconds", type=float, default=15.0)
    args = p.parse_args()
    report = measure(args.deadline_seconds)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(report["confusion_by_variant"])
