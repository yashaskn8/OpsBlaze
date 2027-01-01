"""Single diagnostic replay of the exposed RCAEval archive. No runtime dispatch."""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier
from threadpoolctl import threadpool_limits

from scripts.genesis11_rcaeval_eval import _wilson_95
from scripts.genesis13_enterprise import file_hash
from scripts.rcaeval_fast_pipeline import resolve_rcaeval_cache

OUT = Path("docs/engineering/genesis_xviii")
PINS = {
    "re1": "e55b369e6063ab241391eaa1bbf54724c010d5377f8574691cd3b3e9deb20dab",
    "re2": "9bac2c552f764118d44d4098edd706fa753faa9ff49eec79661ff373bd3a2a2d",
    "re3": "8da251650ad3fcc6bc54a2bdcf665527d67e4dc7c95a34eeb3144791cbaf959a",
}


def summary(ranks):
    a = np.asarray(ranks, dtype=float)
    n = len(a)
    return {
        "n": n,
        "top1": int(sum(a == 1)),
        "top3": int(sum(a <= 3)),
        "top5": int(sum(a <= 5)),
        "mrr": round(float(np.sum(1 / a)) / max(n, 1), 5),
        "top1_wilson95": _wilson_95(int(sum(a == 1)), n) if n else None,
    }


def orthogonal(metric, channel):
    """Only positive surprise beyond a nonnegative affine fit on same-incident metrics."""
    if not np.any(channel):
        return np.zeros_like(metric)
    m = metric - metric.mean()
    value = channel - channel.mean()
    slope = max(0.0, float(value @ m) / max(float(m @ m), 1e-12))
    return np.maximum(0.0, value - slope * m) / max(1e-8, float(channel.max()))


def fit_tree(rows, seed=15, trees=220):
    x, y, w = [], [], []
    for features, truth in rows:
        if truth not in features or len(features) < 2:
            continue
        for node in sorted(features):
            x.append(features[node])
            y.append(int(node == truth))
            w.append(1.0 if node == truth else 1.0 / (len(features) - 1))
    if not x:
        return None
    return ExtraTreesClassifier(n_estimators=trees, random_state=seed, n_jobs=1).fit(
        np.asarray(x, dtype=np.float32),
        np.asarray(y),
        sample_weight=np.asarray(w, dtype=np.float32),
    )


def load():
    import pyarrow.parquet as pq

    incidents = defaultdict(dict)
    for suite, digest in PINS.items():
        path = resolve_rcaeval_cache() / "features" / f"{suite}_v2.parquet"
        if file_hash(path) != digest:
            raise ValueError("RCAEval feature digest mismatch")
        cols = [
            "env",
            "case_id",
            "service",
            "truth",
            "fault",
            "inv_feat",
            "log_err_z",
            "log_novel",
            "tr_self_lat_z",
            "tr_err_z",
            "has_trace",
            "has_log",
        ]
        for row in pq.read_table(path, columns=cols, use_threads=False).to_pylist():
            rec = incidents[row["env"]].setdefault(
                row["case_id"],
                {
                    "truth": row["truth"],
                    "fault": row["fault"],
                    "features": {},
                    "aux": {},
                    "trace": row["has_trace"],
                    "log": row["has_log"],
                },
            )
            s = row["service"]
            rec["features"][s] = row["inv_feat"]
            rec["aux"][s] = [row[k] for k in cols[6:10]]
    if sum(map(len, incidents.values())) != 735:
        raise ValueError("incomplete archive")
    return incidents


def run():
    started = time.perf_counter()
    data = load()
    rows = []
    tie_audit = defaultdict(Counter)
    for target in sorted(data):
        train = [
            (r["features"], r["truth"])
            for env in sorted(data)
            if env[:3] != target[:3] and env[3:] != target[3:]
            for r in data[env].values()
        ]
        model = fit_tree(train)
        test = list(data[target].values())
        vectors = [c["features"][s] for c in test for s in sorted(c["features"])]
        pred = model.predict_proba(vectors)[:, 1]
        offset = 0
        for c in test:
            names = sorted(c["features"])
            metric = pred[offset : offset + len(names)]
            offset += len(names)
            aux = np.arcsinh([[max(0.0, v) for v in c["aux"][s]] for s in names])
            log = orthogonal(metric, aux[:, :2].max(axis=1))
            trace = orthogonal(metric, aux[:, 2:].max(axis=1))
            # Treat the two residuals as potentially redundant, cap the bonus at one channel.
            scores = {
                "standalone": metric,
                "with_log": metric + 0.15 * log,
                "with_trace": metric + 0.15 * trace,
                "joint": metric + 0.15 * np.maximum(log, trace),
            }
            ranks = {}
            for method, score in scores.items():
                order = [names[i] for i in np.argsort(-score, kind="stable")]
                ranks[method] = (
                    order.index(c["truth"]) + 1 if c["truth"] in order else np.inf
                )
                best = float(score.max())
                tied = np.count_nonzero(score == best) > 1
                tie_audit[method].update(
                    zero=int(best <= 0),
                    tied_or_zero=int(tied or best <= 0),
                    unique_correct=int(best > 0 and not tied and ranks[method] == 1),
                )
            rows.append((target, c["fault"], ranks, c["trace"], c["log"]))
        print(
            target,
            sum(r["standalone"] == 1 for t, _, r, _, _ in rows if t == target),
            flush=True,
        )

    def report(subset):
        return {
            m: {
                **summary([r[m] for _, _, r, _, _ in subset]),
                "rescued": sum(
                    r[m] == 1 and r["standalone"] != 1 for _, _, r, _, _ in subset
                ),
                "lost": sum(
                    r[m] != 1 and r["standalone"] == 1 for _, _, r, _, _ in subset
                ),
            }
            for m in rows[0][2]
        }

    results = {
        "exposure": "EXPOSED_REGRESSION_ONLY",
        "sha256": PINS,
        "overall": report(rows),
        "first_rank_audit": dict(tie_audit),
        "by_fault": {
            fault: report([r for r in rows if r[1] == fault])
            for fault in sorted({row[1] for row in rows})
        },
        "by_environment": {
            env: report([r for r in rows if r[0] == env]) for env in sorted(data)
        },
        "observed": dict(Counter(f"log={l},trace={t}" for _, _, _, t, l in rows)),
        "seconds": round(time.perf_counter() - started, 3),
        "promotion_eligible": False,
    }
    print(results["overall"])
    (OUT / "enterprise_rcaeval.json").write_text(
        json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    with threadpool_limits(1):
        run()
