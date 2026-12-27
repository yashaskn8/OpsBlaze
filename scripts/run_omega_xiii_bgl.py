"""Independent public sample replay; never presented as XII's frozen population."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.log_evidence import LineEvidenceModel, observation
from backend.telemetry_intelligence import run_bgl_precision_recovery
from scripts.run_omega_xiii_nab import counts, frontier


def main():
    p = argparse.ArgumentParser()
    p.add_argument("structured_csv", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.structured_csv.stat().st_size > 2 * 1024**2:
        raise ValueError("oversize source")
    raw_sha = hashlib.sha256(a.structured_csv.read_bytes()).hexdigest()
    if raw_sha != "3fe74103c0b02a28514534e2a47257a3f770135ca61afd425bbd3b9d6a31fe26":
        raise ValueError("BGL sample differs from pinned publisher source")
    windows = defaultdict(list)
    with a.structured_csv.open() as f:
        for r in csv.DictReader(f):
            windows[int(r["Timestamp"]) // 300].append(r)
    # Chronological, time-bucket disjoint. No generated EventId/EventTemplate,
    # label, timestamp, scope, or raw node ID goes into classifier text.
    keys = sorted(windows)
    n = len(keys)
    t = n // 2
    v = int(n * 0.7)
    groups = [keys[:t], keys[t:v], keys[v:]]

    def txt(r):
        return observation(r["Level"], r["Component"], r["Content"])

    def aggregate(k):
        rows = windows[k]
        templates = Counter(txt(r) for r in rows)
        return {
            "label_is_anomaly": any(r["Label"] != "-" for r in rows),
            "case_id": str(k),
            "lines": len(rows),
            "distinct_nodes_capped": len({r["Node"] for r in rows}),
            "distinct_templates": len(templates),
            "top_templates": dict(templates.most_common(12)),
            "subsystems": Counter(r["Type"] for r in rows),
            "components": Counter(r["Component"] for r in rows),
            "levels": Counter(r["Level"] for r in rows),
        }

    old = run_bgl_precision_recovery(*[[aggregate(k) for k in g] for g in groups])
    model = LineEvidenceModel()
    train = [r for k in groups[0] for r in windows[k]]
    model.fit([txt(r) for r in train], [int(r["Label"] != "-") for r in train])

    def score(g):
        return np.array(
            [model.score_window(txt(r) for r in windows[k]) for k in g]
        ), np.array([int(aggregate(k)["label_is_anomaly"]) for k in g])

    vs, vy = score(groups[1])
    th, tp, fp, tn, fn = frontier(vy, vs)
    f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
    feasible = np.flatnonzero(fp <= 0.002 * (fp + tn))
    k = feasible[np.argmax(f1[feasible])]
    cut = th[k]
    scores, y = score(groups[2])
    actual = counts(y, scores >= cut)
    out = {
        "dataset_source": "https://github.com/logpai/loghub/blob/dd61d0952749ee7963bde24220d1be5ede023033/BGL/BGL_2k.log_structured.csv",
        "source_sha256": raw_sha,
        "population": "EXPOSED alternative: LogHub 2k sampled lines in nonempty 5-minute windows, not continuous logs or the 1790 original frozen windows",
        "frozen_source_sha_expected": "cf071aa69b6afd2ca01274a8014029d413ce8da6e0b9d42227d5cee5b63e9329",
        "frozen_status": "No frozen file or reproducible construction in supplied Git checkout; official full archive download returned HTTP 403. Cannot claim the original 20 FN improved.",
        "groups": [
            {
                "n": len(g),
                "first_bucket": g[0],
                "last_bucket": g[-1],
                "id_sha256": hashlib.sha256(json.dumps(g).encode()).hexdigest(),
            }
            for g in groups
        ],
        "incumbent": {
            "model": old["selected_model_by_val_only"],
            "score": old["selected_heldout_metrics"],
        },
        "candidate": {
            "model": "development-line char n-gram logistic + max line pooling",
            "validation_threshold": cut,
            "validation": counts(vy, vs >= cut),
            "evaluation": actual,
        },
        "additional_supervision": "Candidate uses development line annotations rather than only window labels; no test labels used for model fitting or thresholding.",
        "failures": [
            {
                "case_id": str(w),
                "outcome": ("FP" if pred else "FN"),
                "score": round(float(s), 6),
            }
            for w, lab, s, pred in zip(groups[2], y, scores, scores >= cut)
            if lab != pred
        ],
        "original_research_targets_satisfied": "UNMEASURED on exact frozen cases",
        "unseen_generalization_measured": False,
        "promotion_eligible": False,
        "command": "python scripts/run_omega_xiii_bgl.py <BGL_2k.log_structured.csv> --out <report>",
    }
    out["related_replay_artifacts"] = [
        "TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json",
        "TITAN_OMEGA_XIII_BGL_CONTEXT_GUARD.json",
        "TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_LINEAGE.json",
    ]
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(out["incumbent"], actual)


if __name__ == "__main__":
    main()
