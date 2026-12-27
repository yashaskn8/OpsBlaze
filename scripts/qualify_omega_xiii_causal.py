"""Paired, label-separated scoring of previously exposed OpenRCA component rankings.

The archive audit re-scores *recorded predictions*, not raw telemetry; raw replay is separate.
Selective success always uses the full case denominator, never giving credit for abstention.
No case IDs or benchmark component names are consulted by the ranking engine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "engineering"
XI = DOCS / "TITAN_OMEGA_XI_CAUSAL_EVALUATION.json"
XII = DOCS / "TITAN_OMEGA_XII_RCA_COMPARISON.json"
OUT = DOCS / "TITAN_OMEGA_XIII_CAUSAL_INTELLIGENCE.json"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def measure(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        raise ValueError("empty evaluation population")
    for row in rows:
        rank = row["rank"]
        if rank is not None and (
            type(rank) is not int
            or not 1 <= rank <= row.get("candidate_count", 1000000)
        ):
            raise ValueError("invalid rank in recorded prediction")
        if type(row["abstain"]) is not bool or type(row["in_candidates"]) is not bool:
            raise ValueError("invalid recorded decision")
        confidence = row.get("confidence")
        if (
            type(confidence) not in (int, float)
            or not math.isfinite(confidence)
            or not 0 <= confidence <= 1
        ):
            raise ValueError("invalid recorded confidence")
    n = len(rows)
    kept = [r for r in rows if not r["abstain"]]

    def count(group, k):
        return sum(1 for r in group if r["rank"] is not None and 1 <= r["rank"] <= k)

    return {
        "n": n,
        "forced_top1_hits": count(rows, 1),
        "forced_top3_hits": count(rows, 3),
        "forced_top1": count(rows, 1) / n,
        "forced_top3": count(rows, 3) / n,
        "forced_mrr": sum((1 / r["rank"] if r["rank"] else 0) for r in rows) / n,
        "answered": len(kept),
        "abstentions": n - len(kept),
        "coverage": len(kept) / n,
        "actionable_top3_hits": count(kept, 3),
        "actionable_top3_all_cases": count(kept, 3) / n,
        "actionable_mrr_all_cases": sum(1 / r["rank"] for r in kept if r["rank"]) / n,
        "actionable_top1_hits": count(kept, 1),
        "actionable_top1_all_cases": count(kept, 1) / n,
        "accuracy_among_answered": count(kept, 1) / len(kept) if kept else None,
        "confidently_wrong_at_0_8": None
        if any(
            str(r.get("confidence_kind", "")).startswith("UNCALIBRATED") for r in rows
        )
        else sum(
            not r["abstain"] and r["rank"] != 1 and r["confidence"] >= 0.8 for r in rows
        ),
        "candidate_recall": sum(r["in_candidates"] for r in rows) / n,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def group(key: str) -> dict[str, Any]:
        return {
            g: measure([r for r in rows if r[key] == g])
            for g in sorted({r[key] for r in rows})
        }

    return {
        "combined": measure(rows),
        "system": group("system"),
        "by_fault": group("fault"),
        "by_date": group("date"),
    }


def paired(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> dict[str, Any]:
    l = {r["case_id"]: r for r in left}
    rr = {r["case_id"]: r for r in right}
    if not l or len(l) != len(left) or len(rr) != len(right) or l.keys() != rr.keys():
        raise ValueError("empty, duplicate or different evaluation case IDs")
    rows = []
    for case_id, a in sorted(l.items()):
        b = rr[case_id]
        if a.get("candidate_set_sha256") != b.get("candidate_set_sha256"):
            raise ValueError("different candidate-set fingerprint: " + case_id)
        if any(
            a[k] != b[k]
            for k in (
                "system",
                "date",
                "root",
                "fault",
                "telemetry_counts",
                "candidate_count",
            )
        ):
            raise ValueError(
                "asymmetric scoring identity or observation coverage: " + case_id
            )
        rows.append(
            {
                "case_id": case_id,
                "system": a["system"],
                "date": a["date"],
                "fault": a["fault"],
                "left_rank": a["rank"],
                "right_rank": b["rank"],
                "left_abstain": a["abstain"],
                "right_abstain": b["abstain"],
            }
        )
    return {
        "left": summarize(left),
        "right": summarize(right),
        "actionable_top1_positive_transfer_ids": [
            r["case_id"]
            for r in rows
            if not (r["left_rank"] == 1 and not r["left_abstain"])
            and (r["right_rank"] == 1 and not r["right_abstain"])
        ],
        "actionable_top1_negative_transfer_ids": [
            r["case_id"]
            for r in rows
            if (r["left_rank"] == 1 and not r["left_abstain"])
            and not (r["right_rank"] == 1 and not r["right_abstain"])
        ],
        "transfer_scope": "positive_transfer_ids and negative_transfer_ids are forced Top1 transitions regardless of abstention",
        "positive_transfer_ids": [
            r["case_id"] for r in rows if r["left_rank"] != 1 and r["right_rank"] == 1
        ],
        "negative_transfer_ids": [
            r["case_id"] for r in rows if r["left_rank"] == 1 and r["right_rank"] != 1
        ],
        "paired_case_rows": rows,
    }


def archive_audit() -> dict[str, Any]:
    a, b = [json.loads(p.read_text()) for p in (XI, XII)]
    if a["dataset_file_sha256"] != b["dataset_file_sha256"]:
        raise ValueError("frozen raw input manifests do not match")
    return {
        "kind": "RECOMPUTED_FROM_ARCHIVED_PER_CASE_PREDICTIONS_NOT_RAW_REPLAY",
        "population": "EXPOSED, injection-time-informed enterprise component localization; not full OpenRCA endpoint or unseen qualification",
        "sha256_inputs": {str(p.relative_to(ROOT)): digest(p) for p in (XI, XII)},
        "original_run_shas": {"v4": a["git_sha"], "v5": b["git_sha"]},
        "engines": ["OMEGA XI v4", "OMEGA XII v5"],
        "comparison": paired(a["per_case_omega_xi_v4"], b["per_case_omega_xii_v5"]),
        "previously_measured_research_comparators": {
            k: {
                "n": v["cases"],
                "forced_top1": v["top1"],
                "forced_top3": v["top3"],
                "mrr": v["mrr"],
            }
            for k, v in b["engines_and_research_baselines"].items()
            if k.endswith("_repro")
        },
        "research_comparator_limit": "Historical implementations are local inspired approximations, not official upstream baseline replicas.",
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--out",
        type=Path,
        default=DOCS / "TITAN_OMEGA_XIII_ARCHIVED_RANK_AUDIT.json",
        help="separate archive-only scorecard, never overwrite measured raw causal evidence",
    )
    args = p.parse_args()
    start = time.monotonic()
    result = archive_audit()
    report = {
        "schema": "omega-xiii-causal-v1",
        "frozen_prediction_reanalysis": result,
        "command": "python scripts/qualify_omega_xiii_causal.py",
        "archive_rescore_seconds": round(time.monotonic() - start, 3),
        "external_holdout": "UNMEASURED",
        "production_qualified": False,
    }
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(
        json.dumps({k: result["comparison"][k]["combined"] for k in ("left", "right")})
    )


if __name__ == "__main__":
    main()
