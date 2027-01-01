"""Offline competition between persistence in a disturbance and in the response."""

import hashlib
import json
import time
from collections import Counter, defaultdict

import numpy as np

from scripts.genesis18_sparse_delay import (
    DOC,
    discover_multilag_edges,
    full_var,
    local_var,
    screen_pairs,
)


def contrast(y, previous, x, previous_x):
    """Same observed adjacent pairs for both hypotheses. Last columns are parents."""
    m = len(y)

    def solve(design, outcome):
        coef, _, rank, _ = np.linalg.lstsq(design, outcome, rcond=None)
        if rank != design.shape[1]:
            return None
        rss = np.sum((outcome - design @ coef) ** 2)
        variance = rss / max(m - rank, 1)
        se = np.sqrt(
            np.maximum(variance * np.diag(np.linalg.pinv(design.T @ design)), 1e-18)
        )
        return coef, rss, np.abs(coef) >= 4 * se

    def fit(active, state):
        a = x[:, active]
        b = previous_x[:, active]
        if state:
            return solve(np.column_stack([np.ones(m), previous, a]), y)
        # Feasible GLS. Re-estimate persistence from residuals on adjacent
        # timestamps only. Estimate the transformed intercept without penalty.
        rho = 0.0
        for _ in range(8):
            res = solve(np.column_stack([np.ones(m), a - rho * b]), y - rho * previous)
            if res is None:
                return None
            coeff = res[0]
            offset = coeff[0] / (1 - rho)
            u = y - a @ coeff[1:] - offset
            v = previous - b @ coeff[1:] - offset
            update = float(np.clip(v @ u / max(v @ v, 1e-12), -0.95, 0.95))
            if abs(rho - update) < 1e-5:
                break
            rho = update
        return solve(np.column_stack([np.ones(m), a - rho * b]), y - rho * previous)

    best = None
    for state in (True, False):
        active = np.ones(x.shape[1], dtype=bool)
        full = fit(active, state)
        if full is None:
            continue
        active = full[2][1 + int(state) :]
        sparse = fit(active, state)
        if sparse is None:
            continue
        bic = m * np.log(max(sparse[1] / m, 1e-16)) + (2 + active.sum()) * np.log(m)
        if best is None or bic < best[0]:
            best = bic, active
    return best[1] if best is not None else np.zeros(x.shape[1], dtype=bool)


def innovations(x, order=6):
    n, d = x.shape
    if n < order + 42:
        return set()
    t = np.arange(order, n)
    z = np.column_stack([x[t - k] for k in range(1, order + 1)])
    y = x[t]
    scores = screen_pairs(z, y)
    edges = set()
    for j in range(d):
        idx = np.flatnonzero((scores[:, j] >= 3) & (np.arange(order * d) % d != j))
        if not len(idx):
            continue
        idx = idx[np.argsort(-scores[idx, j], kind="stable")[:12]]
        design = z[:, idx]
        finite = np.isfinite(design).all(axis=1) & np.isfinite(y[:, j])
        rows = np.flatnonzero(finite[1:] & finite[:-1]) + 1
        if len(rows) < max(40, 5 * len(idx)):
            continue
        accept = contrast(y[rows, j], y[rows - 1, j], design[rows], design[rows - 1])
        for k in idx[accept]:
            edges.add((int(k % d), j, int(k // d + 1)))
    return edges


def fresh(seed, *, audit=False):
    rng = np.random.default_rng(int(seed, 16))
    for family in (
        "heterogeneous",
        "endogenous",
        "white",
        "missing",
        "repeated",
        "hidden",
    ):
        for _ in range(64):
            n = int(rng.integers(440, 720))
            x = rng.standard_t(8, (n, 8))
            rho = rng.uniform(0.28, 0.69, 8) * rng.choice([-1, 1], 8)
            if family == "white":
                rho *= 0
            edges = []
            for v, parents in (
                (2, [0]),
                (3, [0, 1]),
                (4, [1]),
                (5, [2, 3]),
                (6, [3, 4]),
            ):
                for u in parents:
                    lags = rng.choice(
                        np.arange(1, 7),
                        2 if family == "repeated" and v == 2 else 1,
                        replace=False,
                    )
                    for lag in lags:
                        edges.append(
                            (
                                u,
                                v,
                                int(lag),
                                rng.uniform(0.57, 0.88) * rng.choice([-1, 1]),
                            )
                        )
            for j in range(8):
                for u, v, lag, w in edges:
                    if v == j and family == "endogenous":
                        x[lag:, v] += x[:-lag, u] * w
                for t in range(1, n):
                    x[t, j] += rho[j] * x[t - 1, j]
                for u, v, lag, w in edges:
                    if v == j and family != "endogenous":
                        x[lag:, v] += x[:-lag, u] * w
            if family == "missing":
                x[rng.random(x.shape) < 0.04] = np.nan
            keep = rng.permutation(np.arange(int(family == "hidden"), 8))
            pos = {j: i for i, j in enumerate(keep)}
            truth = {(pos[u], pos[v], lag) for u, v, lag, _ in edges if u in pos}
            if audit:
                # Simulator-only treatment arms for paired red-team analysis.
                yield family, x[:, keep], truth, (x, keep, edges)
            else:
                yield family, x[:, keep], truth


def original(x):
    obj = discover_multilag_edges(x)
    return {(u, v, k) for (u, v), lags in obj.edge_lags.items() for k in lags}


def evaluate(seed):
    methods = {
        "g17": original,
        "full_var": full_var,
        "sparse": local_var,
        "innovation": innovations,
    }
    records = defaultdict(list)
    cpu = Counter()
    digest = hashlib.sha256()
    inputs = hashlib.sha256()
    for key, x, truth in fresh(seed):
        inputs.update(x.tobytes())
        row = []
        for name, fn in methods.items():
            start = time.process_time()
            found = fn(x)
            cpu[name] += time.process_time() - start
            digest.update(str(sorted(found)).encode())
            row.append(
                [
                    int(found == truth),
                    len(found - truth),
                    len(truth - found),
                    len(found & truth),
                    int(not found),
                ]
            )
        for tag in ("all", key):
            records[tag].append(row)
    results = {}
    rng = np.random.default_rng(1889)
    for key, rows in records.items():
        arr = np.array(rows)
        delta = arr[:, -1:, 0] - arr[:, :-1, 0]
        draw = rng.integers(len(arr), size=(3000, len(arr)))
        results[key] = {
            "n": len(arr),
            "scores": dict(zip(methods, arr.sum(axis=0).tolist(), strict=True)),
            "ci95_vs_reference": dict(
                zip(
                    list(methods)[:-1],
                    np.quantile(delta[draw].mean(axis=1), [0.025, 0.975], axis=0)
                    .T.round(6)
                    .tolist(),
                    strict=True,
                )
            ),
        }
    return {
        "columns": ["exact", "extra", "missed", "true_positive", "empty"],
        "panels": results,
        "cpu_s": cpu,
        "inputs_sha256": inputs.hexdigest(),
        "predictions_sha256": digest.hexdigest(),
    }


if __name__ == "__main__":
    seed = json.loads((DOC / "innovation_protocol.json").read_text())["seed"]
    (DOC / "innovation.json").write_text(json.dumps(evaluate(seed), indent=2) + "\n")
