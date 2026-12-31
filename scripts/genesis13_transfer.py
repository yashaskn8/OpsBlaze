"""Leave one entire RCAEval architecture out. Service identity is only a grouping key."""

from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path

import numpy as np

from scripts.genesis12_rcaeval_eval import CACHE, _load_matrix

OUT = Path(".venv/g13")
METHODS = ("peak", "sustained", "student", "effect", "learned_max", "relative_shift")


def features(pre, post, names):
    """Each metric competes with the same measurement at peer services."""
    valid = (np.isfinite(pre).sum(0) >= 10) & (np.isfinite(post).sum(0) >= 5)
    pre, post = pre[:, valid], post[:, valid]
    names = np.asarray(names)[valid]
    if not len(names):
        return {}
    # Fast path for synchronized matrices, ignoring gaps instead of imputing zero.
    q = (
        np.quantile
        if np.isfinite(pre).all() and np.isfinite(post).all()
        else np.nanquantile
    )
    lo, mid, hi = q(pre, [0.25, 0.5, 0.75], axis=0)
    mad = q(np.abs(pre - mid), 0.5, axis=0) * 1.4826
    scale = np.maximum.reduce(
        [hi - lo, mad, 0.05 * q(np.abs(pre), 0.75, axis=0), np.full(len(mid), 1e-6)]
    )
    z = (post - mid) / scale
    raw = np.abs(z)
    delta = q(z, 0.5, axis=0)
    for _ in range(5):
        w = 5 / (4 + (z - delta) ** 2)
        den = np.nansum(w, axis=0)
        delta = np.where(
            den > 1e-9, np.nansum(w * z, axis=0) / np.maximum(den, 1e-9), delta
        )
    llr = 5 * np.nansum(np.log1p(z * z / 4) - np.log1p((z - delta) ** 2 / 4), axis=0)
    density = np.sum(raw >= 2, axis=0) / np.isfinite(post).sum(0)
    peak = np.nanmax(np.abs(post - np.nanmean(pre, axis=0)), axis=0) / np.maximum(
        np.nanstd(pre, axis=0), 1e-6
    )
    p50, p75 = q(raw, [0.5, 0.75], axis=0)
    onset = raw[: max(3, len(raw) // 4)]
    early = np.nansum(np.log1p(onset), axis=0) / np.maximum(
        1, np.isfinite(onset).sum(0)
    )
    # Relative displacement and consistency discriminate global traffic changes
    # from a local mechanism change, even when raw units differ across sensors.
    direct = np.array(
        [
            peak,
            0.55 * p50 + 0.45 * p75,
            np.sqrt(np.maximum(0, llr)),
            np.abs(delta) * np.sqrt(density),
            density,
            early,
            np.abs(np.nanmean(np.sign(z), axis=0)),
            np.abs(np.nanmean(post, axis=0) - mid)
            / np.maximum(np.nanstd(post, axis=0) + scale, 1e-6),
        ]
    )
    peer = np.log1p(direct)
    for metric in set(names[:, 1]):
        mask = names[:, 1] == metric
        peer[:, mask] -= np.median(peer[:, mask], axis=1, keepdims=True)
    evidence = np.vstack((direct, np.maximum(0, peer)))
    rows = {}
    for service in sorted(set(names[:, 0])):
        block = evidence[:, names[:, 0] == service]
        if not np.any(block[0]):
            continue
        best = block.max(1)
        second = np.sort(block, axis=1)[:, -2] if block.shape[1] > 1 else best * 0
        rows[str(service)] = np.r_[best, second]
    if not rows:
        return {}
    mx = np.max(list(rows.values()), axis=0)
    return {s: np.r_[v, v / np.maximum(1e-12, mx)] for s, v in rows.items()}


def cases(path):
    with zipfile.ZipFile(path) as z:
        files = {}
        for name in sorted(z.namelist()):
            if name.endswith(("/data.csv", "/simple_data.csv")):
                key = name.rsplit("/", 1)[0]
                if key not in files or name.endswith("/data.csv"):
                    files[key] = name
        for key, name in sorted(files.items()):
            if key + "/inject_time.txt" not in z.namelist():
                continue
            instant = float(z.read(key + "/inject_time.txt"))
            mat, cols = _load_matrix(z, name)
            with z.open(name) as f:
                header = f.readline().decode().strip().split(",")
            metrics = [h.rsplit("_", 1)[-1] for h in header if h != "time"]
            if len(metrics) != len(cols):
                raise ValueError("schema changed")
            rows = features(
                mat[mat[:, 0] < instant, 1:],
                mat[mat[:, 0] >= instant, 1:],
                [(s, m) for (_, s), m in zip(cols, metrics, strict=True)],
            )
            if not rows:
                raise ValueError("empty incident")
            truth, fault = key.split("/")[-2].rsplit("_", 1)
            yield rows, truth, fault


def fit(train, width):
    from sklearn.ensemble import ExtraTreesClassifier

    x, y = [], []
    for rows, truth, _ in train:
        for s, row in rows.items():
            x.append(row[:width])
            y.append(int(s == truth))
    return ExtraTreesClassifier(
        n_estimators=128, min_samples_leaf=2, random_state=13, n_jobs=1
    ).fit(x, y)


def heldout(name):
    import pyarrow.parquet as pq

    from scripts.genesis11_rcaeval_eval import _service_from_col
    from scripts.genesis12_rcaeval_eval import _resolve_rcaeval_cache

    _ext_re3 = _resolve_rcaeval_cache() / "re3"
    cache = _ext_re3 if _ext_re3.exists() else (OUT / "enterprise_data/re3")
    from scripts.genesis13_enterprise import pinned_json
    from scripts.genesis13_enterprise_re3 import ROSTER

    manifest = pinned_json(cache / "roster.json", ROSTER)
    folders = sorted({r.split("/")[0] for r in manifest})
    for i, folder in enumerate(folders):
        if not folder.startswith("re3" + name.lower() + "_"):
            continue
        path = cache / str(i)
        for file in ("metrics.parquet", "inject_time.txt"):
            if (
                hashlib.sha256((path / file).read_bytes()).hexdigest()
                != manifest[folder + "/" + file]
            ):
                raise ValueError("invalid archive hash")
        table = pq.read_table(path / "metrics.parquet")
        x = np.column_stack([c.to_numpy() for c in table.columns])
        if table.column_names[0] != "time":
            raise ValueError("time axis missing")
        t = float((path / "inject_time.txt").read_text())
        labels = [
            (_service_from_col(h), h.rsplit("_", 1)[-1]) for h in table.column_names[1:]
        ]
        rows = features(x[x[:, 0] < t, 1:], x[x[:, 0] >= t, 1:], labels)
        yield rows, folder.split("_")[1], folder.split("_")[2]


def run():
    start = time.process_time()
    records = {}
    report = {"sources": {}, "domains": {}}
    for name in ("OB", "SS", "TT"):
        path = CACHE / f"RE1-{name}.zip"
        with path.open("rb") as f:
            report["sources"][name] = hashlib.file_digest(f, "sha256").hexdigest()
        records[name] = list(cases(path))
        if len(records[name]) != 125:
            raise ValueError("roster changed")
        print(name, "projected", flush=True)
    report["project_cpu"] = time.process_time() - start
    for panel in ("RE1", "RE3"):
        for name, original in records.items():
            test = original if panel == "RE1" else list(heldout(name))
            if len(test) != (125 if panel == "RE1" else 30):
                raise ValueError("test population changed")
            train = [r for key, rs in records.items() if key != name for r in rs]
            start = time.process_time()
            x = np.stack([row for rows, _, _ in test for row in rows.values()])
            matrix = np.column_stack(
                [
                    x[:, :4],
                    *[fit(train, k).predict_proba(x[:, :k])[:, 1] for k in (4, None)],
                ]
            )
            elapsed = time.process_time() - start
            ranks = []
            idx = 0
            for rows, truth, fault in test:
                rank = []
                for col in matrix[idx : idx + len(rows)].T:
                    ordered = sorted(
                        rows, key=dict(zip(rows, col, strict=True)).get, reverse=True
                    )
                    rank.append(
                        ordered.index(truth) + 1 if truth in ordered else np.inf
                    )
                ranks.append(rank)
                idx += len(rows)
            ranks = np.array(ranks)
            domain = {
                "n": len(test),
                "fit_score_cpu": elapsed,
                "prediction_hash": hashlib.sha256(matrix.tobytes()).hexdigest(),
                "labels_hash": hashlib.sha256(
                    json.dumps([t for _, t, _ in test]).encode()
                ).hexdigest(),
            }
            for m, r in zip(METHODS, ranks.T, strict=True):
                domain[m] = {
                    "top": [int((r <= k).sum()) for k in (1, 3, 5)],
                    "mrr": float(np.mean(1 / r)),
                    "wins_losses_vs_student": [
                        int(((r == 1) & (ranks[:, 2] > 1)).sum()),
                        int(((r > 1) & (ranks[:, 2] == 1)).sum()),
                    ],
                    "by_fault": {
                        f: int(
                            ((r == 1) & np.array([b == f for _, _, b in test])).sum()
                        )
                        for f in sorted({b for _, _, b in test})
                    },
                }
            report["domains"][panel + "-" + name] = domain
            print(panel, name, [domain[m]["top"][0] for m in METHODS], flush=True)
    (OUT / "transfer.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    run()
