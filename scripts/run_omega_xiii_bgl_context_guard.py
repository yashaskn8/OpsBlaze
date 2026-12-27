"""Precommitted second-wave operating rule. The previous full-archive endpoint is already exposed."""

import argparse
import gzip
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.context_log_guard import (
    fit_context_certificates,
    guarded_decision,
)
from scripts.run_omega_xiii_full_bgl import counts, deltas, digest, incumbent


def replay(cache):
    with gzip.open(cache, "rt") as f:
        data = json.load(f)
    rows = data["buckets"]
    n = len(rows)
    if sum(r["lines"] for r in rows) != 4747963:
        raise ValueError("not the full pinned corpus")
    for r in rows:
        r["top_templates"] = dict(r["templates"][:12])
    train, val, test = rows[: n // 2], rows[n // 2 : int(n * 0.7)], rows[int(n * 0.7) :]
    table = fit_context_certificates(data["dev_line_counts"], train)
    name, report, (vs, ts) = incumbent(train, val, test)
    threshold = report[name]["threshold"]

    def predictions(g, ref, policy):
        if policy is None:
            return ref
        return np.array(
            [
                guarded_decision(base, (s for s, _ in r["templates"]), table, **policy)
                for base, r in zip(ref, g, strict=True)
            ],
            dtype=bool,
        )

    vy = np.array([int(r["label_is_anomaly"]) for r in val])
    bv = vs >= threshold
    base_val = counts(vy, bv)
    # Hard incumbent non-regression on validation confusion counts, not a moving decision threshold.
    # Do not touch model/threshold/ballot after evaluation. Baseline wins unresolved ties.
    policies = [None] + [
        {"days": d, "margin": m, "allow_clear": c}
        for d in (1, 2, 3)
        for m in (0.80, 0.95)
        for c in (False, True)
    ]
    candidates = [
        {"policy": p, "validation": counts(vy, predictions(val, bv, p))}
        for p in policies
    ]
    eligible = [
        r
        for r in candidates
        if r["validation"]["fp"] <= base_val["fp"]
        and r["validation"]["tp"] >= base_val["tp"]
        and r["validation"]["precision"] >= base_val["precision"]
    ]
    selected = max(
        eligible, key=lambda r: (r["validation"]["tp"], -r["validation"]["fp"])
    )
    # Only now access the endpoint labels; no test results returned by incumbent() or used in selection.
    y = np.array([int(r["label_is_anomaly"]) for r in test])
    bp = ts >= threshold
    gp = predictions(test, bp, selected["policy"])
    ids = [r["id"] for r in test]
    changes = {
        "recovered_fn": (y == 1) & ~bp & gp,
        "added_fn": (y == 1) & bp & ~gp,
        "recovered_fp": (y == 0) & bp & ~gp,
        "added_fp": (y == 0) & ~bp & gp,
    }
    return {
        "schema": "opsblaze/bgl-selective-context-guard-v1",
        "source": "TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json",
        "corpus_lines": 4747963,
        "operating_rules": "Baseline, or a 1/2/3 distinct-UTC-day historical observation guard with Wilson support >=.80/.95 and optional all-observations-normal clearance. Unknown or disputed signatures defer to selected XII model. Fixed before this policy's test; no per-case heldout content used to design it.",
        "fit": "Earliest half only: dated template presence and historic positive/normal line counts. No evaluation label/token/group identifiers in inference.",
        "selection": "Choose only candidates with TP >= incumbent, FP <= incumbent and precision >= incumbent on middle chronological validation. Maximize TP then minimize FP; incumbent wins ties.",
        "validation_candidates": candidates,
        "selected": selected,
        "development_window_count": len(train),
        "validation_window_count": len(val),
        "evaluation_window_count": len(test),
        "evaluation_id_sha256": digest(ids),
        "incumbent_model": name,
        "incumbent": counts(y, bp),
        "context_guard": counts(y, gp),
        "paired_differences": {k: int(m.sum()) for k, m in changes.items()},
        "changed_case_ids": {
            k: [i for i, z in zip(ids, m) if z] for k, m in changes.items()
        },
        "paired_digest": digest(
            [[i, int(v), int(a), int(b)] for i, v, a, b in zip(ids, y, bp, gp)]
        ),
        "uncertainty": deltas(y, bp, gp, ids),
        "limitations": [
            "Previously exposed evaluation interval. This second-wave policy was frozen before its own evaluation but is not a pristine blind claim. No case-level heldback inspection was used in constructing it.",
            "Same historical HPC environment; does not replace original missing 1790-window frozen cohort, external validation, operational shadow measurement or deployment.",
        ],
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    out = replay(args.cache)
    args.output.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(out["selected"], out["incumbent"], out["context_guard"])
