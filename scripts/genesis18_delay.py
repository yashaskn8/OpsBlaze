"""Test displaced correlation between children of an observed delayed parent."""

import hashlib
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from backend.investigator.temporal_latent import discover_multilag_edges

DOC = Path("docs/engineering/genesis_xviii")


def separated(x, candidates):
    """Retest only exact time alignments. Keep unidentified or unsupported contrasts.

    For w->u at a and w->v at b, u[t-(b-a)] and v[t] both depend on w[t-b].
    Condition on this earlier input even when it predates the putative source.
    Compare nested regression BIC on identical rows, including own history.
    """
    keep = set(candidates)
    parents = defaultdict(set)
    for u, v, lag in candidates:
        parents[v].add((u, lag))
    for u, v, lag in candidates:
        controls = sorted(
            (w, b) for w, b in parents[v] if w != u and (w, b - lag) in parents[u]
        )
        if not controls or len(controls) > 6:
            continue
        t = np.arange(max(b for _, b in controls), len(x))
        mat = np.column_stack(
            [
                np.ones(len(t)),
                x[t - 1, v],
                *[x[t - b, w] for w, b in controls],
                x[t - lag, u],
                x[t, v],
            ]
        )
        mat = mat[np.isfinite(mat).all(axis=1)]
        if len(mat) < max(40, 8 * mat.shape[1]):
            continue
        design, y = mat[:, :-1], mat[:, -1]
        beta, _, rank, _ = np.linalg.lstsq(design, y, rcond=None)
        if rank != design.shape[1]:
            continue
        small = design[:, :-1]
        null = np.linalg.lstsq(small, y, rcond=None)[0]
        rss = np.sum((y - design @ beta) ** 2)
        base = np.sum((y - small @ null) ** 2)
        if rss > 0 and len(y) * np.log(base / rss) <= np.log(len(y)):
            keep.remove((u, v, lag))
    return keep


def full_var(x, order=6):
    """Full six-lag VAR, same finite row mask across coefficients, |t| >= 4."""
    t = np.arange(order, len(x))
    block = np.column_stack(
        [np.ones(len(t)), *[x[t - k] for k in range(1, order + 1)], x[t]]
    )
    block = block[np.isfinite(block).all(axis=1)]
    d = x.shape[1]
    design, y = block[:, :-d], block[:, -d:]
    if len(block) <= design.shape[1] + 10:
        return set()
    beta, _, rank, _ = np.linalg.lstsq(design, y, rcond=None)
    if rank != design.shape[1]:
        return set()
    var = ((y - design @ beta) ** 2).sum(axis=0) / (len(y) - rank)
    inv = np.diag(np.linalg.inv(design.T @ design))
    score = np.abs(beta[1:]) / np.sqrt(var * inv[1:, None])
    return {
        (int(i % d), int(j), int(i // d + 1))
        for i, j in zip(*np.nonzero(score >= 4), strict=True)
        if i % d != j
    }


def panel(seed):
    rng = np.random.default_rng(int(seed, 16))
    for family in (
        "fork",
        "direct_and_common",
        "missing",
        "chain",
        "parents",
        "serial_null",
    ):
        for _ in range(80):
            n = int(rng.integers(350, 661))
            x = rng.standard_t(rng.integers(5, 14), size=(n, 6))
            i, j, k = map(int, rng.choice(6, 3, replace=False))
            a, b = sorted(map(int, rng.choice(np.arange(1, 7), 2, replace=False)))
            edges = [(i, j, a), (i, k, b)]
            if family == "direct_and_common":
                edges.append((j, k, b - a))
            elif family == "chain":
                edges[1] = (j, k, b - a)
            elif family == "parents":
                edges[0] = (j, k, a)
            elif family == "serial_null":
                edges = []
                for t in range(1, n):
                    x[t] += 0.36 * x[t - 1]
            for u, v, lag in edges:
                x[lag:, v] += (
                    rng.choice([-1, 1]) * rng.uniform(0.54, 1.03) * x[:-lag, u]
                )
            if family == "missing":
                x[rng.random(x.shape) < 0.045] = np.nan
            yield family, x, set(edges)


def evaluate(seed):
    cases = defaultdict(list)
    cpu = Counter()
    digest = hashlib.sha256()
    inputs = hashlib.sha256()
    for family, x, truth in panel(seed):
        inputs.update(x.tobytes())
        start = time.process_time()
        obj = discover_multilag_edges(x, max_lag=6)
        old = {(u, v, lag) for (u, v), lags in obj.edge_lags.items() for lag in lags}
        cpu["discovery"] += time.process_time() - start
        start = time.process_time()
        new = separated(x, old)
        cpu["additional_conditioning"] += time.process_time() - start
        start = time.process_time()
        baseline = full_var(x)
        cpu["full_var"] += time.process_time() - start
        scores = []
        for found in (old, baseline, new):
            digest.update(str(sorted(found)).encode())
            scores.append([int(found == truth), len(found - truth), len(truth - found)])
        cases[family].append(scores)
        cases["all"].append(scores)
    output = {}
    rng = np.random.default_rng(1880)
    for family, items in cases.items():
        arr = np.asarray(items)
        draw = rng.integers(len(arr), size=(3000, len(arr)))
        diff = (arr[:, 2:3, 0] - arr[:, :2, 0])[draw].mean(axis=1)
        output[family] = {
            "n": len(items),
            "counts": dict(
                zip(
                    ("g17", "full_var", "conditioned"),
                    arr.sum(axis=0).tolist(),
                    strict=True,
                )
            ),
            "gain_ci95_vs_g17_and_var": np.quantile(diff, [0.025, 0.975], axis=0)
            .round(5)
            .tolist(),
        }
    return {
        "columns": ["exact", "extra", "missed"],
        "results": output,
        "cpu_s": cpu,
        "inputs_sha256": inputs.hexdigest(),
        "predictions_sha256": digest.hexdigest(),
    }


if __name__ == "__main__":
    seed = json.loads((DOC / "lag_protocol.json").read_text())["seed"]
    (DOC / "lag.json").write_text(json.dumps(evaluate(seed), indent=2) + "\n")
