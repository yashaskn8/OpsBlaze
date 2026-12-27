"""Frozen public OpenStack classification by acquisition workload and observed signature group."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

WORKLOADS = ("DEPL", "NET", "STO")
METHODS = ("logistic", "hgb")
SPLIT_SHA = "6f7c7382de74cd1df6109c61746b5db9dab2fdf7e22ed53812bccaee3e9799ba"


def checked(path, sha):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("frozen bytes changed: " + path.name)
    return data


def confusion(y, flag):
    return np.array(
        [(y & flag).sum(), (~y & flag).sum(), (~y & ~flag).sum(), (y & ~flag).sum()],
        dtype=int,
    )


def metrics(c):
    t, f, n, m = map(int, c)

    def ratio(v, d):
        return v / d if d else None

    return {
        "tp": t,
        "fp": f,
        "tn": n,
        "fn": m,
        "n": t + f + n + m,
        "positives": t + m,
        "negatives": n + f,
        "prevalence": ratio(t + m, t + f + n + m),
        "precision": ratio(t, t + f),
        "recall": ratio(t, t + m),
        "f1": ratio(2 * t, 2 * t + f + m),
        "fpr": ratio(f, f + n),
        "fnr": ratio(m, t + m),
        "accuracy": ratio(t + n, t + f + n + m),
    }


def aucs(y, s):
    if not y.any() or y.all():
        return {
            "ap": None,
            "roc_auc": None,
            "reason": "single true class in this fixed cohort",
        }
    return {
        "ap": float(average_precision_score(y, s)),
        "roc_auc": float(roc_auc_score(y, s)),
    }


def adjudicate(partitions, label_dir, files, pins):
    split = json.loads(checked(partitions, SPLIT_SHA))["workloads"]
    for w in WORKLOADS:
        checked(files[w], pins[w])
    pooled = np.zeros((2, 4), int)
    clusters = []
    summary = {}
    rng = np.random.default_rng(20261227)
    for w in WORKLOADS:
        rows = split[w]
        test = [r for r in rows if r["split"] == "test"]
        exp = np.array([r["row"] for r in test])
        a = np.load(files[w], allow_pickle=False)
        if (
            a.dtype != np.dtype("float64")
            or a.shape != (len(test), 5)
            or not np.array_equal(a[:, 0], exp)
        ):
            raise ValueError("unaligned or partial held cohort")
        if (
            not np.isfinite(a).all()
            or np.any((a[:, 1:3] < 0) | (a[:, 1:3] > 1))
            or not np.isin(a[:, 3:], [0, 1]).all()
        ):
            raise ValueError("invalid score or decision")
        labels = (
            (label_dir / ("openstack_" + w + ".txt"))
            .read_text(encoding="utf-8-sig")
            .splitlines()
        )
        if len(labels) != len(rows):
            raise ValueError("unaligned labels")
        limit = 6 if w == "DEPL" else 4
        ys = [int(labels[i].strip()) for i in exp]
        if any(not 1 <= v <= limit for v in ys):
            raise ValueError("unexpected publisher class")
        y = np.array([v != limit for v in ys])
        grouped = defaultdict(list)
        for i, r in enumerate(test):
            grouped[r["group"]].append(i)
        stat = {}
        mat = np.empty((len(grouped), 2, 4), int)
        for j, m in enumerate(METHODS):
            flag = a[:, 3 + j].astype(bool)
            c = confusion(y, flag)
            pooled[j] += c
            stat[m] = metrics(c) | aucs(y, a[:, 1 + j])
            for z, idx in enumerate(grouped.values()):
                mat[z, j] = confusion(y[idx], flag[idx])
        clusters.append(mat)
        summary[w] = {"signatures": len(grouped), "methods": stat}
    micro = {m: metrics(pooled[j]) for j, m in enumerate(METHODS)}
    dist = defaultdict(list)
    for _ in range(4000):
        t = sum(
            (a[rng.integers(0, len(a), len(a))].sum(axis=0) for a in clusters),
            start=np.zeros((2, 4), int),
        )
        left, right = map(metrics, t)
        for name in ("f1", "precision", "recall", "fpr", "accuracy"):
            if left[name] is not None and right[name] is not None:
                dist[name].append(right[name] - left[name])
    interval = {
        k: {
            "valid_resamples": len(v),
            "percentile_95": np.quantile(v, [0.025, 0.975]).tolist(),
        }
        for k, v in dist.items()
    }
    return {
        "workloads": summary,
        "micro": micro,
        "paired_signature_resampled_micro_deltas": interval,
        "split_sha256": SPLIT_SHA,
        "prediction_sha256": pins,
        "source_revision": "df5824e0433848436c390aa8c4c57099ec2ae0a2",
        "notes": "Binary failure experiment classification, not early detection. All reserved rows. 4000 paired signature-cluster resamples separately within each workload, seed 20261227. Public authors' controlled corpus; no real cloud or streaming performance claim.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("partition", type=Path)
    p.add_argument("labels", type=Path)
    for k in WORKLOADS:
        p.add_argument(k, type=Path)
        p.add_argument(k + "_sha")
    a = p.parse_args()
    print(
        json.dumps(
            adjudicate(
                a.partition,
                a.labels,
                {k: getattr(a, k) for k in WORKLOADS},
                {k: getattr(a, k + "_sha") for k in WORKLOADS},
            ),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
