"""Independent SMD: reject partial/hindsight alignments; true score-based AP and ROC."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

IDS = tuple(f"machine-{i}-2" for i in (1, 2, 3))


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def evaluate(y, score, pred):
    if not y.any() or y.all() or not np.isfinite(score).all():
        raise ValueError(
            "binary population with both classes and finite scores required"
        )
    started = np.flatnonzero(pred & ~np.r_[False, pred[:-1]])
    on = np.flatnonzero(y & ~np.r_[False, y[:-1]])
    off = np.flatnonzero(y & ~np.r_[y[1:], False])
    overlap = []
    start_delay = []
    duplicate = carried = 0
    for a, b in zip(on, off, strict=True):
        pts = np.flatnonzero(pred[a : b + 1])
        k = np.searchsorted(started, [a, b + 1])
        if len(pts):
            overlap.append(int(pts[0]))
        if k[1] > k[0]:
            start_delay.append(int(started[k[0]] - a))
            duplicate += int(k[1] - k[0] - 1)
        carried += bool(a and pred[a] and pred[a - 1])
    tp = int((y & pred).sum())
    fp = int((~y & pred).sum())
    fn = int((y & ~pred).sum())
    tn = int((~y & ~pred).sum())
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn),
        "fpr": fp / (fp + tn),
        "fnr": fn / (fn + tp),
        "accuracy": (tp + tn) / len(y),
        "f1": 2 * tp / (2 * tp + fp + fn),
        "average_precision": float(average_precision_score(y, score)),
        "roc_auc": float(roc_auc_score(y, score)),
        "episodes": len(on),
        "overlap_delays_samples": overlap,
        "new_start_delays_samples": start_delay,
        "carried_in": carried,
        "false_starts_outside_truth": int((~y[started]).sum()),
        "duplicate_starts_within_episode": duplicate,
    }


def score_pairs(
    label_dir, pred_dir, pins, *, machine_ids=IDS, methods=("marginal", "subspace")
):
    if (
        len(machine_ids) != len(set(machine_ids))
        or len(methods) != 2
        or len(set(methods)) != 2
    ):
        raise ValueError("nonunique evaluation arms or machine roster")
    if set(pins) != set(machine_ids):
        raise ValueError("missing or unexpected machine")
    for k in machine_ids:
        if sha(pred_dir / (k + ".npy")) != pins[k]:
            raise ValueError("predictions changed before label scoring")
    results = {}
    for k in machine_ids:
        matrix = np.load(pred_dir / (k + ".npy"), allow_pickle=False)
        labels = np.loadtxt(label_dir / (k + ".txt"), dtype=float)
        if (
            matrix.shape != (len(labels), 4)
            or matrix.dtype != np.dtype("float64")
            or not np.isin(labels, [0, 1]).all()
            or not np.isin(matrix[:, 2:], [0, 1]).all()
        ):
            raise ValueError("bad roster, shape, or values")
        results[k] = {
            m: evaluate(
                labels.astype(bool), matrix[:, i], matrix[:, i + 2].astype(bool)
            )
            for i, m in enumerate(methods)
        }
    summary = {}
    for m in methods:
        group = [v[m] for v in results.values()]
        totals = {
            key: sum(r[key] for r in group)
            for key in (
                "tp",
                "fp",
                "fn",
                "tn",
                "episodes",
                "false_starts_outside_truth",
                "duplicate_starts_within_episode",
                "carried_in",
            )
        }
        a, b, c, d = (totals[key] for key in ("tp", "fp", "fn", "tn"))
        delays = [x for r in group for x in r["new_start_delays_samples"]]
        summary[m] = dict(
            totals,
            precision=a / (a + b) if a + b else None,
            recall=a / (a + c),
            f1=2 * a / (2 * a + b + c),
            fpr=b / (b + d),
            macro_machine_ap=float(np.mean([r["average_precision"] for r in group])),
            macro_machine_roc_auc=float(np.mean([r["roc_auc"] for r in group])),
            new_start_episodes=len(delays),
            overlap_episodes=sum(len(r["overlap_delays_samples"]) for r in group),
            median_new_start_delay_samples=float(np.median(delays)) if delays else None,
        )
    return {
        "machines": results,
        "summary": summary,
        "prediction_sha256": pins,
        "label_sha256": {k: sha(label_dir / (k + ".txt")) for k in machine_ids},
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "limits": f"Only {len(machine_ids)} designated machines. Preserve per-machine differences. No time units, population transfer or cross-machine score comparability assumed.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("pins", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            score_pairs(
                args.labels, args.predictions, json.loads(args.pins.read_text())
            ),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
