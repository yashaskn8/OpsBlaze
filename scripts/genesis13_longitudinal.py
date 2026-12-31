"""Chronological ranking transfer. All cases after day five are reserved for grading."""

import csv
import hashlib
import json
import math
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from scripts.genesis12_openrca_ingest import _ingest_csv_into_series
from scripts.genesis13_enterprise import HISTORY, file_hash, pinned_json, seconds
from scripts.genesis13_enterprise_acquire import DAYS
from scripts.genesis13_enterprise_model import (
    fit_transfer,
    grade,
    metric_evidence,
    relative_features,
    transfer_order,
)

ROOT = Path(".venv/g13")
CACHE = ROOT / "enterprise_data"
OLD = Path(".venv/g12/openrca")


def project(windows):
    families = {}
    services, z, sustained = metric_evidence(windows, families)
    if not services:
        return {}, {}, {"peak": [], "sustained": [], "peer": []}
    relative = relative_features(families, services, {})
    # Keep channel identity across time, never a service name. A single maximum
    # collapses distinct mechanisms and rewards services with more measurements.
    sparse = defaultdict(dict)
    grouped = defaultdict(list)
    for (s, k), (a, b) in windows.items():
        grouped[len(a), len(b)].append((s, k, a, b))
    for batch in grouped.values():
        x, y = (np.asarray([r[i] for r in batch]) for i in (2, 3))
        loc = np.median(x, axis=1)
        residual = y - loc[:, None]
        scale = np.maximum.reduce(
            [np.std(x, axis=1), 0.01 * abs(loc), np.full(len(loc), 1e-6)]
        )
        delta = residual / scale[:, None]
        step = np.cumsum(delta, axis=1) / np.sqrt(np.arange(1, y.shape[1] + 1))
        contrasts = np.column_stack(
            (
                delta.min(1),
                delta.max(1),
                np.median(delta, axis=1),
                np.abs(step).max(1),
                np.mean(abs(delta) >= 2, axis=1),
            )
        )
        for (service, k, *_), v in zip(batch, contrasts, strict=True):
            sparse[service][k] = v
    by_sensor = defaultdict(list)
    for row in sparse.values():
        for k, v in row.items():
            by_sensor[k].append(v)
    center = {k: np.median(v, axis=0) for k, v in by_sensor.items()}
    peak = {
        k: np.maximum(np.max(abs(np.array(v) - center[k]), axis=0), 1e-6)
        for k, v in by_sensor.items()
    }
    vectors = {}
    for s, features in sparse.items():
        # Explicit channel support distinguishes an observed, unchanged sensor
        # from absent data. Only development sensors enter the fitted vocabulary.
        row = {f"family/{i}": v for i, v in enumerate(relative[s])}
        for k, v in features.items():
            row[f"kpi/{k}/present"] = 1.0
            for i, value in enumerate((v - center[k]) / peak[k]):
                row[f"kpi/{k}/{i}"] = value
        vectors[s] = row
    rank = lambda d: sorted(d, key=lambda s: (-d[s], s))
    return (
        relative,
        vectors,
        {
            "peak": rank(z),
            "sustained": rank(sustained),
            "peer": rank({s: e.metric for s, e in services.items()}),
        },
    )


def extract(folder, times, files):
    data = defaultdict(list)
    paths = [
        (path, digest)
        for path, digest in files.items()
        if path.startswith(folder + "/metric/")
    ]
    if not paths:
        raise ValueError("missing telemetry date")
    for rel, digest in paths:
        p = OLD / rel if (OLD / rel).is_file() else CACHE / rel
        if file_hash(p) != digest:
            raise ValueError("metric digest mismatch")
        _ingest_csv_into_series(p, data, min(times) - 1800, max(times) + 600)
    for rows in data.values():
        rows.sort()
    for t in times:
        windows = {}
        for key, pts in data.items():
            a, b, c = (
                bisect_left(pts, (t - 1800,)),
                bisect_left(pts, (t,)),
                bisect_right(pts, (t + 600, math.inf)),
            )
            if b - a >= 5 and c - b >= 2:
                windows[key] = ([v for _, v in pts[a:b]], [v for _, v in pts[b:c]])
        yield project(windows)


def fit(examples):
    from sklearn.feature_extraction import DictVectorizer

    vectorizer = DictVectorizer(sparse=True)
    vectorizer.fit([v for _, rows, _ in examples for v in rows.values()])

    def vectorize(rows):
        if not rows:
            return {}
        return dict(
            zip(rows, vectorizer.transform(list(rows.values())).toarray(), strict=True)
        )

    a = fit_transfer([(features, label) for features, _, label in examples])
    b = fit_transfer([(vectorize(rows), label) for _, rows, label in examples])

    def predict(features, rows):
        return {
            "local_family": transfer_order(a, features),
            "local_sensor": transfer_order(b, vectorize(rows)),
        }

    return predict


def run():
    past = pinned_json(
        HISTORY, "7cd7c7b62c2f26db9c1b9dce9fba36b3a6834adb348ac866451e1df246a5104d"
    )
    files = past["provenance"]["files"].copy()
    prior = pinned_json(
        CACHE / "manifest.json",
        "bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8",
    )
    fresh = pinned_json(
        CACHE / "subsequent.json",
        "0713847b73818e36868eee3b23c351230c74579edf0f36d7fafcb1b5f8d08d61",
    )
    files.update(
        {k: v["parts"]["0"] for k, v in (prior | fresh).items() if "/metric/" in k}
    )
    report = {"input_manifest": file_hash(CACHE / "subsequent.json"), "domains": {}}
    for domain, days in DAYS.items():
        start = time.process_time()
        record = domain + "/record.csv"
        if file_hash(OLD / record) != files[record]:
            raise ValueError("record mismatch")
        dates = defaultdict(list)
        with (OLD / record).open(encoding="utf8") as f:
            for r in csv.DictReader(f):
                t = seconds(r["timestamp"])
                dates[
                    datetime.fromtimestamp(t + 28800, UTC).strftime("%Y_%m_%d")
                ].append((t, r["component"].strip()))
        if sorted(dates)[:5] != list(days):
            raise ValueError("chronological split changed")
        training = []
        predictions = []
        answers = []
        by_date = {}
        for date in sorted(dates):
            times, labels = zip(*dates[date], strict=True)
            rows = extract(domain + "/telemetry/" + date, times, files)
            if date in days:
                training.extend(
                    (a, b, label) for (a, b, _), label in zip(rows, labels, strict=True)
                )
                if date == days[-1]:
                    predict = fit(training)
            else:
                orders = [base | predict(a, b) for a, b, base in rows]
                if len(orders) != len(labels):
                    raise ValueError("omitted incident")
                predictions.extend(orders)
                answers.extend(labels)
                by_date[date] = {
                    key: grade([r[key] for r in orders], labels) for key in orders[0]
                }
            print(domain, date, len(times), flush=True)
        report["domains"][domain] = {
            "training": len(training),
            "days": by_date,
            "metrics": {
                k: grade([o[k] for o in predictions], answers) for k in predictions[0]
            },
            "predictions": hashlib.sha256(
                json.dumps(predictions, sort_keys=True).encode()
            ).hexdigest(),
            "labels": hashlib.sha256(json.dumps(answers).encode()).hexdigest(),
            "cpu_seconds": time.process_time() - start,
        }
    return report


if __name__ == "__main__":
    (ROOT / "longitudinal.json").write_text(json.dumps(run(), indent=2) + "\n")
