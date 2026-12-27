"""Paired, chronological, research-only replay over the complete derived BGL archive."""

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import platform
import sys
from pathlib import Path

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.supervised_log_signatures import SupervisedLogSignatures
from backend.telemetry_intelligence import (
    _bgl_numeric_features,
    _bgl_observable_text,
    select_threshold_on_val,
)
from scripts.run_omega_xiii_bgl_exemplars import counts


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def constrained_cut(y, scores, cap=0.002):
    """Group tied scores; rank operating points by F1, then stricter threshold."""
    order = np.argsort(-scores, kind="stable")
    s, truth = scores[order], y[order]
    ends = np.r_[np.flatnonzero(s[:-1] != s[1:]), len(s) - 1]
    tp = np.cumsum(truth)[ends]
    fp = ends + 1 - tp
    f1 = 2 * tp / np.maximum(1, ends + 1 + sum(y))
    ok = fp <= cap * (len(y) - sum(y))
    options = np.flatnonzero(ok)
    if not options.size or f1[options].max() == 0:
        return float(np.nextafter(s[0], np.inf))
    return float(s[ends[options[np.argmax(f1[options])]]])


def incumbent(train, val, test):
    """Fit the same three supervised models that compete in XII's validation ballot."""
    rows = (train, val, test)
    scaler = StandardScaler()
    vector = TfidfVectorizer(
        max_features=320,
        ngram_range=(1, 2),
        min_df=2,
        token_pattern=r"[A-Za-z0-9_<>:-]{2,}",
    )
    xs = []
    for idx, g in enumerate(rows):
        nums = np.asarray([_bgl_numeric_features(r) for r in g], dtype=float)
        docs = [_bgl_observable_text(r) for r in g]
        numeric = scaler.fit_transform(nums) if not idx else scaler.transform(nums)
        text = vector.fit_transform(docs) if not idx else vector.transform(docs)
        xs.append(np.hstack([numeric, text.toarray()]))
    y, vy = [
        np.asarray([r["label_is_anomaly"] for r in g], dtype=int) for g in (train, val)
    ]
    lr = LogisticRegression(
        C=3.0, max_iter=1000, class_weight="balanced", random_state=42
    )
    gb = HistGradientBoostingClassifier(
        max_depth=6, learning_rate=0.08, max_iter=180, random_state=42
    )
    scores = {}
    for name, model in (
        ("regularized_logistic_tfidf", lr),
        ("gradient_boosted_tfidf", gb),
    ):
        model.fit(xs[0], y)
        scores[name] = tuple(model.predict_proba(x)[:, 1] for x in xs[1:])
    scores["calibrated_heterogeneous_ensemble"] = tuple(
        0.45 * a + 0.55 * b for a, b in zip(*scores.values())
    )
    report = {}
    for name, (v, _) in scores.items():
        th = select_threshold_on_val(
            vy.tolist(), v.tolist(), min_recall=0.985, max_fpr=0.01
        )
        report[name] = {"threshold": th, "validation": counts(vy, v >= th)}
    # XII chooses the first in insertion order in a validation F1 tie.
    best = max(report, key=lambda k: report[k]["validation"]["f1"])
    return best, report, scores[best]


def line_channels(train_counts, query_texts):
    """Obtain development-fitted evidence for the fixed observable vocabulary."""
    model = SupervisedLogSignatures.fit(train_counts)
    lookup = {
        text: (result.lexical, result.smoothed_history)
        for text, result in zip(query_texts, model.score(query_texts), strict=True)
    }
    return lookup, model.metadata


def deltas(y, ref, candidate, ids):
    def summarize(a, b):
        return counts(a, b)

    # Adjacent windows are dependent. Resample entire UTC-day blocks; descriptive, not a release test.
    days = np.asarray(ids) // 288
    blocks = []
    for day in np.unique(days):
        z = days == day
        pair = [summarize(y[z], p[z]) for p in (ref, candidate)]
        blocks.append([[m[key] for key in ("tp", "fp", "tn", "fn")] for m in pair])
    table = np.asarray(blocks)
    rng = np.random.default_rng(13)
    out = []
    for _ in range(1000):
        tp, fp, tn, fn = (
            table[rng.integers(0, len(table), size=len(table))].sum(axis=0).T
        )
        calc = (
            tp / np.maximum(1, tp + fp),
            tp / np.maximum(1, tp + fn),
            2 * tp / np.maximum(1, 2 * tp + fp + fn),
            fp / np.maximum(1, fp + tn),
        )
        out.append([stat[1] - stat[0] for stat in calc])
    return {
        "bootstrap_unit": "UTC days with observations; 1000 paired resamples, seed 13",
        "n_days": len(table),
        "percentile_95ci_delta": {
            m: list(np.quantile(np.array(out)[:, i], [0.025, 0.975]))
            for i, m in enumerate(("precision", "recall", "f1", "fpr"))
        },
    }


def evaluate(cache):
    with gzip.open(cache, "rt") as f:
        doc = json.load(f)
    rows = doc["buckets"]
    if (
        doc.get("schema") != 1
        or len(rows) < 10
        or any(a["id"] >= b["id"] for a, b in zip(rows, rows[1:]))
    ):
        raise ValueError("incomplete or overlapping chronological observations")
    source_rows = sum(r["lines"] for r in rows)
    development_lines = sum(r["lines"] for r in rows[: len(rows) // 2])
    if (
        source_rows != 4747963
        or sum(z[2] for z in doc["dev_line_counts"]) != development_lines
    ):
        raise ValueError("cache is not a complete pinned-source aggregation")
    for r in rows:
        r["top_templates"] = dict(r["templates"][:12])
    n = len(rows)
    groups = (rows[: n // 2], rows[n // 2 : int(0.7 * n)], rows[int(0.7 * n) :])
    yv, yt = [
        np.asarray([r["label_is_anomaly"] for r in g], dtype=int) for g in groups[1:]
    ]
    ref_name, ref_report, (rv, rt) = incumbent(*groups)
    ref_cut = ref_report[ref_name]["threshold"]
    texts = sorted({t for r in rows for t, _ in r["templates"]})
    ls, line_meta = line_channels(doc["dev_line_counts"], texts)

    def channels(g, window_scores):
        rowscores = np.array(
            [np.max([ls[t] for t, _ in r["templates"]], axis=0) for r in g]
        )
        return np.column_stack((rowscores, window_scores))

    vch = channels(groups[1], rv)
    # Fixed, simple validation ballot and operating point. No test labels enter this choice.
    candidates = []
    for w in (
        (1, 0, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 1, 0),
        (0, 1, 1),
        (1, 0, 1),
        (1, 1, 1),
    ):
        s = vch @ w / sum(w)
        th = constrained_cut(yv, s)
        candidates.append(
            {
                "weights": w,
                "threshold": th,
                "validation": counts(yv, s >= th),
                "validation_ap": float(average_precision_score(yv, s)),
            }
        )
    winner = max(
        candidates,
        key=lambda r: (r["validation"]["f1"], r["validation_ap"], -sum(r["weights"])),
    )
    s = channels(groups[2], rt) @ winner["weights"] / sum(winner["weights"])
    ep = s >= winner["threshold"]
    bp = rt >= ref_cut
    ids = [r["id"] for r in groups[2]]
    masks = {
        "both_correct": (bp == yt) & (ep == yt),
        "both_wrong": (bp != yt) & (ep != yt),
        "recovered_fn": (yt == 1) & ~bp & ep,
        "added_fn": (yt == 1) & bp & ~ep,
        "recovered_fp": (yt == 0) & bp & ~ep,
        "added_fp": (yt == 0) & ~bp & ep,
    }
    return {
        "schema": "opsblaze/full-bgl-paired-replay-v1",
        "rows": sum(r["lines"] for r in rows),
        "nonempty_five_minute_windows": n,
        "cohorts": [
            {
                "n": len(g),
                "lines": sum(r["lines"] for r in g),
                "positive": sum(r["label_is_anomaly"] for r in g),
                "first": g[0]["id"],
                "last": g[-1]["id"],
                "id_sha256": digest([r["id"] for r in g]),
            }
            for g in groups
        ],
        "incumbent": {
            "selected": ref_name,
            "candidates": ref_report,
            "test": counts(yt, bp),
            "test_ap": float(average_precision_score(yt, rt)),
        },
        "candidate": {
            "channels": [
                "NB ratio token/bigram logistic, strongest line",
                "development count posterior with lexical fallback, strongest line",
                "incumbent supervised whole-window context probability",
            ],
            "development": line_meta,
            "candidates": candidates,
            "selected": winner,
            "test": counts(yt, ep),
            "test_ap": float(average_precision_score(yt, s)),
        },
        "paired_decisions_sha256": digest(
            [[i, int(y), int(a), int(b)] for i, y, a, b in zip(ids, yt, bp, ep)]
        ),
        "paired_changes": {k: int(mask.sum()) for k, mask in masks.items()},
        "changed_cases": {
            k: [i for i, selected in zip(ids, mask) if selected]
            for k, mask in masks.items()
            if k not in ("both_correct", "both_wrong")
        },
        "uncertainty": deltas(yt, bp, ep, ids),
        "source": {
            "original": "https://github.com/logpai/loghub",
            "derived": "https://huggingface.co/datasets/logfit-project/BGL/tree/09a26419fc644a2f96e96d18080397f0e212c8a6",
            "license": "HF other; original LogHub academic/research restrictions. No raw data redistributed.",
            "sha256": [
                "d4d09771c98b9d0e6d7aade32aaec67ad032b0c7ca0669f2ce0f717715e2633a",
                "d36c5e685fe321b7101d3e50c59cdbfff1d4e1e1df991ad4ba64e315d48bf415",
            ],
            "shard_rows": [2373982, 2373981],
            "shard_bytes": [63010057, 60936461],
        },
        "methods": "All nonempty five-minute Unix timestamp buckets across both shards sorted chronologically. First 50% for fitting, next 20% for selection, final 30% once for scoring. XII supervised candidate ballot preserves model recipes, feature construction, validation threshold policy and tie order. Report compares same case IDs and score opportunity. Candidate may use additional historical line annotations; neither model observes current labels. Code frozen before test results.",
        "limits": [
            "Different construction from XII frozen 1790 cases; exact incident overlap unverified; never splice these percentages into XII headline.",
            "One historical HPC system, shared text signatures and temporal dependence across chronological cohorts. Neither unseen environment, independent external qualification, nor prospective live deployment.",
            "Observational research only. No autonomous actions, runtime model replacement or rollout.",
        ],
        "versions": {
            "python": platform.python_version(),
            "sklearn": sklearn.__version__,
            "numpy": np.__version__,
        },
        "observed_utc": datetime.now(timezone.utc).isoformat(),
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(args.cache)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(
        "complete:",
        result["cohorts"],
        result["incumbent"]["test"],
        result["candidate"]["test"],
    )
