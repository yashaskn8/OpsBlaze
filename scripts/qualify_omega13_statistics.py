"""Read-only audit of immutable XII evidence. No training or external effects."""

import argparse
import hashlib
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from random import Random

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.qualification_statistics import clustered_negative_controls

BASE = "757900dbf4c6c4ab808cdf2a596dd2321f047117"
PREFIX = "docs/engineering/TITAN_OMEGA_XII_"


def read_frozen(suffix):
    raw = subprocess.check_output(["git", "show", f"{BASE}:{PREFIX}{suffix}.json"])
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def group_summary(rows, seed=20261227, repeats=2000):
    """Resample recorded dates within each system. Not external qualification."""
    if type(repeats) is not int or not 40 <= repeats <= 10000 or type(seed) is not int:
        raise ValueError("invalid grouped resampling configuration")
    if any(
        not isinstance(r, dict)
        or type(r.get("abstain")) is not bool
        or not all(
            isinstance(r.get(k), str) and r[k].strip()
            for k in ("case_id", "system", "date")
        )
        or (r.get("rank") is not None and (type(r["rank"]) is not int or r["rank"] < 1))
        or "rank" not in r
        for r in rows
    ):
        raise ValueError("untyped or incomplete case receipt")
    if not rows or len({r["case_id"] for r in rows}) != len(rows):
        raise ValueError("nonempty, unique-scored case identities required")
    by_system = defaultdict(lambda: defaultdict(list))
    for r in rows:
        rank = r["rank"] if not r["abstain"] else None
        health = (
            int(rank == 1),
            int(rank is not None and 1 <= rank <= 3),
            1 / rank if rank is not None and rank >= 1 else 0,
        )
        by_system[r["system"]][r["date"]].append(health)

    def summarize(vals):
        return {
            name: round(sum(r[ix] for r in vals) / len(vals), 6)
            for ix, name in enumerate(("top1", "top3", "mrr"))
        }

    rng = Random(seed)
    draws = []
    for _ in range(repeats):
        vals = []
        for family in sorted(by_system):
            series = by_system[family]
            days = sorted(series)
            for day in rng.choices(days, k=len(days)):
                vals.extend(series[day])
        draws.append(summarize(vals))
    overall = {}
    by = {}
    for family, series in by_system.items():
        vals = [v for day in series.values() for v in day]
        by[family] = {
            "case_count": len(vals),
            "date_groups": len(series),
            **summarize(vals),
        }
    all_vals = [
        v for series in by_system.values() for day in series.values() for v in day
    ]
    for key, value in summarize(all_vals).items():
        vals = sorted(d[key] for d in draws)
        overall[key] = {
            "point": value,
            "exploratory_group_resampling_range_95": [
                vals[int(0.025 * repeats)],
                vals[int(0.975 * repeats) - 1],
            ],
        }
    raw = [r["rank"] for r in rows]
    abstentions = sum(bool(r["abstain"]) for r in rows)
    return {
        "rank_only_ignoring_abstention_not_actionable": {
            "top1_hits": sum(r == 1 for r in raw),
            "top3_hits": sum(r is not None and 1 <= r <= 3 for r in raw),
            "mrr": round(
                sum(1 / r for r in raw if r is not None and r >= 1) / len(raw), 6
            ),
        },
        "prediction_coverage": (len(rows) - abstentions) / len(rows),
        "policy": "abstentions count as misses on all actionable metrics, including MRR",
        "exposure": "EXPOSED, committed case predictions; not a fresh raw-telemetry engine run",
        "case_count": len(rows),
        "abstained": sum(r["abstain"] for r in rows),
        "by_system": by,
        "overall": overall,
        "seed": seed,
        "replicates": repeats,
        "sampling": "Within-system bootstrap of whole date clusters; five dates total. "
        "Range measures sensitivity only, not calibrated external confidence.",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    stats, h1 = read_frozen("STATISTICAL_QUALIFICATION")
    rca, h2 = read_frozen("RCA_COMPARISON")
    cap = stats["operational_false_security_alarm_bound"]
    b = cap["breakdown"]
    executed = {k: v for k, v in b.items() if k != "nab_heldout_normal_segments"}
    verdict = clustered_negative_controls(
        executed,
        not_scored={"nab_heldout_normal_segments": b["nab_heldout_normal_segments"]},
        false_alarms=cap["false_security_alarms_observed"],
        repeated_scenarios=max(0, b["structured_operational_outage_controls"] - 1),
    )
    nab, h3 = read_frozen("NAB_RECALL_RECOVERY")
    bgl, h4 = read_frozen("BGL_FALSE_POSITIVE_ANALYSIS")
    report = {
        "schema": "omega13-independent-stats-v1",
        "frozen_revision": BASE,
        "source_receipt_sha256": {
            "STATISTICAL_QUALIFICATION": h1,
            "RCA_COMPARISON": h2,
            "NAB_RECALL_RECOVERY": h3,
            "BGL_FALSE_POSITIVE_ANALYSIS": h4,
        },
        "freeze_erratum": {
            "field": "TITAN_OMEGA_XIII_INDEPENDENT_FREEZE.json populations.NAB",
            "archived_typo": "174-segment",
            "verified_original_heldout_segments": sum(
                nab["segment_recovery"]["selected_heldout_metrics"][k]
                for k in ("tp", "fp", "tn", "fn")
            ),
            "reason": "Typographical denominator in the frozen review plan. The original receipt is unchanged: 65 positive and 96 negative segments. Distinct from the 24-series streaming task.",
        },
        "historical_claim": {
            "reported_count": cap["total_distinct_non_duplicated_observations"],
            "claimed_iid_upper_bound": cap[
                "one_sided_95pct_clopper_pearson_upper_bound"
            ],
            "accepted_as_population_bound": False,
            "adjudication": verdict,
            "source_review": "scripts/run_titan_omega_xii_qualification.py at frozen revision lines 330–376; classifier routing backend/historical_incident_engine.py lines 215–240. Counts reconciled from archived evidence, not a new replay.",
        },
        "bootstrap_corrections": {
            "bgl_reported_f1": bgl["selected_heldout_metrics"]["f1"],
            "archived_bootstrap_point_bgl_f1": stats["block_bootstrap_cis"][
                "bgl_selected_f1"
            ]["point_estimate"],
            "nab_reported_f1": nab["segment_recovery"]["selected_heldout_metrics"][
                "f1"
            ],
            "archived_bootstrap_point_nab_f1": stats["block_bootstrap_cis"][
                "nab_zero_leak_f1"
            ]["point_estimate"],
            "nab_selected": nab["segment_recovery"]["selected_model_by_val_only"],
            "cause": "Bootstrap mean incorrectly labeled sample point estimate; XII NAB exported logistic scores for a selected rolling MAD detector and used a gradient-boosting threshold. Supersede these interval claims rather than guessing replacement intervals.",
        },
        "local_reaggregation_of_v5_case_predictions": group_summary(
            rca["per_case_omega_xii_v5"]
        ),
        "production": {
            "promotion_eligible": False,
            "real_world_effect_authorized": False,
            "external_acceptance": False,
        },
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
