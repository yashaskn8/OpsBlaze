"""Compile source-pinned RCA results, preserving evidence level and all evaluated variants.

First replay raw files using scripts/replay_omega_xiii_causal.py. Use --snapshot full.json
(or metrics.json) once to preserve its per-case predictions in docs/engineering. A later
invocation without --snapshot recomputes the scorecard from these recorded predictions;
this is not itself a fresh raw replay. The independent-qualification status never changes.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.shortlist_policy import guarded_shortlist
from scripts.qualify_omega_xiii_causal import (
    DOCS,
    OUT,
    XI,
    XII,
    archive_audit,
    digest,
    measure,
    paired,
)

PROOFS = DOCS / "omega_xiii_rca"
METHODS = {
    "v4",
    "v5",
    "v6_directional_peers",
    "v8_capacity_witness",
    "v7_pairwise_date_crossfit",
    "v7_guarded_shortlist",
    "baro_style",
}


def read(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 16_000_000:
        raise ValueError("excessive evaluation record")

    def reject(v: str) -> None:
        raise ValueError(f"nonfinite JSON number: {v}")

    with path.open(encoding="utf-8") as f:
        return json.load(f, parse_constant=reject)


def write(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")


def validate_source_population(raw: dict[str, Any]) -> None:
    """Bind projections to frozen labels and exact raw bytes, never just a count or a filename."""
    reference = read(XII)
    manifest = reference["dataset_file_sha256"]
    days = raw.get("dates", [])
    if (
        not isinstance(days, list)
        or not 1 <= len(days) <= 5
        or len(days) != len(set(days))
        or any(not isinstance(manifest.get(day), dict) for day in days)
    ):
        raise ValueError("unknown, empty or duplicate frozen population")
    expected = {}
    for day in days:
        record = day.split("/", 1)[0] + "/record.csv"
        expected[record] = manifest[record]
        expected.update(
            {
                day + "/" + filename: sha
                for filename, sha in manifest[day].items()
                if raw["scope"] == "full" or filename.startswith("metric_")
            }
        )
    if expected != raw["raw_input_sha256"]:
        raise ValueError(
            "raw input digest manifest does not match requested frozen population"
        )
    identities = {
        r["case_id"]: (r["system"], r["date"], r["root"], r["fault"])
        for r in reference["per_case_omega_xii_v5"]
        if r["system"] + "/" + r["date"] in days
    }
    actual = {
        r["case_id"]: (r["system"], r["date"], r["root"], r["fault"])
        for r in raw["per_case"]["v4"]
    }
    if actual != identities:
        raise ValueError("evaluation cases differ from frozen labeled population")
    folds = raw["pairwise_folds"]
    if "v7_pairwise_date_crossfit" not in raw["per_case"]:
        if folds:
            raise ValueError("unexpected folds without fitted scorer")
        return
    all_ids = set(identities)
    dates = {d for _, d, _, _ in identities.values()}
    if len(folds) != len(dates) or {f["test_date"] for f in folds} != dates:
        raise ValueError("missing or repeated evaluation fold")
    for fold in folds:
        held = {
            case
            for case, (_system, day, _root, _fault) in identities.items()
            if day == fold["test_date"]
        }
        if (
            sorted(fold["test_case_ids"]) != sorted(held)
            or sorted(fold["train_case_ids"]) != sorted(all_ids - held)
            or sorted(fold["train_dates"]) != sorted(dates - {fold["test_date"]})
        ):
            raise ValueError(
                "date/incident leakage or untracked missing training cases"
            )


def compact(raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("scope") not in ("metrics", "full") or set(raw["per_case"]) - METHODS:
        raise ValueError("unknown input population or algorithm")
    validate_source_population(raw)
    payload = {
        k: raw[k]
        for k in (
            "scope",
            "population",
            "computed_from",
            "raw_input_sha256",
            "dates",
            "pairwise_folds",
            "seconds",
            "replay_script_sha256",
            "per_case",
        )
    }
    baseline = payload["per_case"]["v4"]
    if "v7_pairwise_date_crossfit" in payload["per_case"]:
        challenger = payload["per_case"]["v7_pairwise_date_crossfit"]
        paired(baseline, challenger)
        indexed = {r["case_id"]: r for r in challenger}
        reranked = []
        for r in baseline:
            other = indexed[r["case_id"]]
            order = guarded_shortlist(
                r["top3"], other["top1"], proposer_abstains=other["abstain"]
            )
            # Ground truth is used only to score the already-fixed output ordering. Outside
            # the first three places nothing moved, so no unobserved ranks are imputed.
            rank = order.index(r["root"]) + 1 if r["root"] in order else r["rank"]
            val = {
                **r,
                "rank": rank,
                "top1": order[0] if order else None,
                "top3": list(order),
            }
            if tuple(r["top3"]) != order:
                val.update(
                    confidence=0.0, confidence_kind="UNCALIBRATED_SHORTLIST_REORDER"
                )
            reranked.append(val)
        payload["per_case"]["v7_guarded_shortlist"] = reranked
    for vals in payload["per_case"].values():
        paired(baseline, vals)  # Fail closed on asymmetric labels, coverage or cohorts.
    return payload


def conditional_sign(n_wins: int, n_losses: int) -> float:
    # Exact two-sided paired sign test on discordant binary outcomes. Dates can be correlated;
    # this statistic is a descriptive, case-level sensitivity analysis, not a deployment gate.
    n = n_wins + n_losses
    return (
        min(
            1.0,
            2.0 * sum(math.comb(n, j) for j in range(min(n_wins, n_losses) + 1)) / 2**n,
        )
        if n
        else 1.0
    )


def summary(payload: dict[str, Any]) -> dict[str, Any]:
    rows = payload["per_case"]
    baseline = rows["v4"]
    result: dict[str, Any] = {}
    for name, vals in rows.items():
        data = paired(baseline, vals)
        wins, losses = (
            len(data["positive_transfer_ids"]),
            len(data["negative_transfer_ids"]),
        )
        result[name] = {
            "combined": measure(vals),
            "per_system": data["right"]["system"],
            "per_fault_observed": {
                k: {
                    j: m[j]
                    for j in (
                        "n",
                        "forced_top1_hits",
                        "forced_top3_hits",
                        "actionable_top1_hits",
                        "candidate_recall",
                    )
                }
                for k, m in data["right"]["by_fault"].items()
            },
            "observed_failure_counts": {
                "truth_not_in_observed_entities": sum(
                    not r["in_candidates"] for r in vals
                ),
                "truth_in_shortlist_but_not_first": sum(
                    r["rank"] in (2, 3) for r in vals
                ),
                "truth_below_shortlist": sum(
                    r["rank"] is not None and r["rank"] > 3 for r in vals
                ),
                "abstained_despite_correct_forced_first": sum(
                    r["abstain"] and r["rank"] == 1 for r in vals
                ),
            },
            "per_date": {
                k: {
                    i: s[i]
                    for i in (
                        "n",
                        "forced_top1_hits",
                        "forced_top3_hits",
                        "actionable_top1_hits",
                        "answered",
                    )
                }
                for k, s in data["right"]["by_date"].items()
            },
            "new_actionable_top1_vs_v4": data["actionable_top1_positive_transfer_ids"],
            "lost_actionable_top1_vs_v4": data["actionable_top1_negative_transfer_ids"],
            "new_top1_vs_v4": data["positive_transfer_ids"],
            "lost_top1_vs_v4": data["negative_transfer_ids"],
            "paired_case_sign_p_not_cluster_adjusted": conditional_sign(wins, losses),
        }
    full_parity = {}
    if payload["scope"] == "full":
        archive = {
            "v4": read(XI)["per_case_omega_xi_v4"],
            "v5": read(XII)["per_case_omega_xii_v5"],
        }
        for label, prior in archive.items():
            by_id = {r["case_id"]: r for r in prior}
            keys = (
                "rank",
                "top1",
                "top3",
                "abstain",
                "candidate_count",
                "telemetry_counts",
            )
            diff = [
                r["case_id"]
                for r in rows[label]
                if any(r[k] != by_id[r["case_id"]][k] for k in keys)
            ]
            full_parity[label] = {
                "compared": len(rows[label]),
                "different_case_ids": diff,
            }
    return {
        "scope": payload["scope"],
        "dates": payload["dates"],
        "seconds": payload["seconds"],
        "methods": result,
        "full_replay_vs_archived_prediction_parity": full_parity,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--snapshot",
        action="append",
        type=Path,
        default=[],
        help="preserve fresh replay proof",
    )
    p.add_argument("--out", type=Path, default=OUT)
    a = p.parse_args()
    for path in a.snapshot:
        src = compact(read(path))
        if len(src["dates"]) != len(set(src["dates"])) or not src["dates"]:
            raise ValueError("invalid replay dates")
        part = (
            "all5"
            if len(src["dates"]) == 5
            else "-".join(k.replace("/", "_") for k in src["dates"])
        )
        write(PROOFS / ("replay_" + src["scope"] + "_" + part + ".json"), src)
    replay = {}
    for path in sorted(PROOFS.glob("replay_*.json")):
        replay[path.name] = {
            "proof": str(path.relative_to(ROOT)),
            "sha256": digest(path),
            **summary(compact(read(path))),
        }
    fixed = read(PROOFS / "protocol.json")
    diagnostics = read(PROOFS / "development_diagnostics.json")
    result = {
        "schema": "titan-omega-xiii-causal-intelligence/v2",
        "independent_unseen_or_production_qualified": False,
        "frozen_protocol": fixed,
        "fresh_raw_evaluations": replay,
        "single_date_development_diagnostics": diagnostics,
        "frozen_prediction_reanalysis": archive_audit(),
        "data_classes": {
            "artifact_rescore": "same outcomes recomputed, no raw data",
            "fresh_replay": "historical, publicly exposed, injection timestamp known; diagnosis only, no detection-time inference",
            "date_crossfit": "training excludes all cases on the evaluated date; design and benchmark were previously exposed; this is not external validation",
            "protected_holdout": "UNMEASURED; no registered independent embargoed data supplied",
        },
        "recommendation": "Keep the existing serving engine and qualification gates. Experimental scorers are not deployment defaults; do not imply protected, real-production or treatment-effect accuracy from these data.",
    }
    write(a.out, result)
    for key, entry in replay.items():
        print(
            key,
            {
                k: (
                    r["combined"]["forced_top1_hits"],
                    r["combined"]["forced_top3_hits"],
                    r["combined"]["n"],
                )
                for k, r in entry["methods"].items()
            },
        )


if __name__ == "__main__":
    main()
