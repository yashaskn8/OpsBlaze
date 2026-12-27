"""Paired exposed BGL replay; freeze selection on development/validation only."""

import argparse
import csv
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.exemplar_log_detector import (
    ContrastiveExemplars,
    LogObservation,
)


def counts(y, decisions):
    tp, fp, tn, fn = [
        int(np.sum(z))
        for z in (
            (y == 1) & decisions,
            (y == 0) & decisions,
            (y == 0) & ~decisions,
            (y == 1) & ~decisions,
        )
    ]
    return dict(
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=tp / max(1, tp + fp),
        recall=tp / max(1, tp + fn),
        f1=2 * tp / max(1, 2 * tp + fp + fn),
        fpr=fp / max(1, fp + tn),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv_file", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    buckets = defaultdict(list)
    with args.csv_file.open() as fd:
        for row in csv.DictReader(fd):
            buckets[int(row["Timestamp"]) // 300].append(
                (
                    LogObservation(row["Level"], row["Component"], row["Content"]),
                    int(row["Label"] != "-"),
                )
            )
    keys = sorted(buckets)
    n = len(keys)
    train, valid, test = (
        keys[: n // 2],
        keys[n // 2 : int(n * 0.7)],
        keys[int(n * 0.7) :],
    )

    def observations(group):
        return [r for k in group for r, _ in buckets[k]]

    def truth(group):
        return np.array([max(y for _, y in buckets[k]) for k in group])

    def scores(model, group):
        values = model.scores(observations(group))
        starts = np.r_[0, np.cumsum([len(buckets[k]) for k in group])[:-1]]
        return np.maximum.reduceat(values, starts.astype(int))

    train_obs = observations(train)
    train_labels = [y for k in train for _, y in buckets[k]]
    vy = truth(valid)
    candidates = []
    # Select the maximum recall threshold at <=0.2% validation FPR. Among
    # equally good thresholds choose the midpoint of the separating score gap.
    for analyzer in ("word", "char_wb"):
        model = ContrastiveExemplars(analyzer)
        model.fit(train_obs, train_labels)
        s = scores(model, valid)
        vals = np.unique(s)
        cuts = np.r_[
            np.nextafter(vals[0], -np.inf),
            (vals[:-1] + vals[1:]) / 2,
            np.nextafter(vals[-1], np.inf),
        ]
        feasible = [(counts(vy, s >= cut), float(cut)) for cut in cuts]
        metric, cut = max(
            (a for a in feasible if a[0]["fpr"] <= 0.002),
            key=lambda a: (a[0]["recall"], a[0]["precision"], a[1]),
        )
        candidates.append(
            (metric, float(average_precision_score(vy, s)), analyzer, cut, model)
        )
    metric, ap, analyzer, cut, model = max(
        candidates, key=lambda c: (c[0]["f1"], c[1], c[2] == "word")
    )
    # Only the validation-selected model is scored on the remaining cohort.
    y, s = truth(test), scores(model, test)
    active = s >= cut
    result = {
        "schema": "opsblaze/bgl-exposed-exemplar-v1",
        "input_sha256": hashlib.sha256(args.csv_file.read_bytes()).hexdigest(),
        "dataset": "LogHub BGL 2k structured CSV, immutable dd61d0952749ee7963bde24220d1be5ede023033; academic/research license, source data not redistributed",
        "cohorts": [
            {
                "windows": len(g),
                "id_sha256": hashlib.sha256(json.dumps(g).encode()).hexdigest(),
            }
            for g in (train, valid, test)
        ],
        "features": "Level, Component and sanitized Content only, no identity, timestamp, generated templates or label in scoring",
        "training_supervision": "line labels on earlier development windows; max line score per nonempty five-minute window",
        "validation_candidates": [
            {"analyzer": a, "threshold": t, "metrics": m, "average_precision": v}
            for m, v, a, t, _ in candidates
        ],
        "selected": {
            "analyzer": analyzer,
            "threshold": cut,
            "validation_average_precision": ap,
        },
        "evaluation": counts(y, active),
        "evaluation_average_precision": float(average_precision_score(y, s)),
        "error_cases": [
            {"bucket": k, "outcome": "FP" if pred else "FN"}
            for k, lab, pred in zip(test, y, active)
            if lab != pred
        ],
        "evaluation_claim": "EXPOSED diagnostic sample, excludes empty windows. No independent or full-corpus qualification.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(analyzer, result["evaluation"])


if __name__ == "__main__":
    main()
