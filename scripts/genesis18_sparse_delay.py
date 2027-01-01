"""Offline sparse distributed-lag estimation under incomplete recording."""

import hashlib
import json
import time
from collections import Counter, defaultdict

import numpy as np

from scripts.genesis18_delay import DOC, discover_multilag_edges, full_var, separated


def screen_pairs(lagged, outcome):
    # Pairwise sufficient statistics with exact finite masks.
    a = np.isfinite(lagged).astype(float)
    b = np.isfinite(outcome).astype(float)
    u = np.where(a, lagged, 0.0)
    v = np.where(b, outcome, 0.0)
    counts = a.T @ b
    den = np.maximum(counts, 1.0)
    sum_x = u.T @ b
    sum_y = a.T @ v
    cross = u.T @ v - sum_x * sum_y / den
    xx = (u * u).T @ b - sum_x**2 / den
    yy = a.T @ (v * v) - sum_y**2 / den
    evidence = np.where(
        (counts >= 32) & (xx > 1e-9) & (yy > 1e-9),
        np.abs(cross) * np.sqrt(counts) / np.sqrt(np.maximum(xx * yy, 1e-18)),
        0.0,
    )
    return evidence


def local_var(x, order=6, *, screen=True):
    """Screen pairwise, refit on joint observations of the selected parents only.

    Keep own history for adjustment. Ranking uses centered pairwise correlations
    and their effective sample sizes. No zero fill enters a fitted model.
    """
    n, d = x.shape
    if n <= order + 24:
        return set()
    t = np.arange(order, n)
    lagged = np.column_stack([x[t - k] for k in range(1, order + 1)])
    candidates = np.arange(order * d)
    outcome = x[t]
    if screen:
        evidence = screen_pairs(lagged, outcome)
    result = set()
    for target in range(d):
        idx = candidates
        if screen:
            # Include lag-one self even if the marginal screen fails. Bound joint
            # masking when the number of telemetry channels is large.
            rank = evidence[:, target]
            active = np.flatnonzero(rank >= 3.0)
            active = active[np.argsort(-rank[active], kind="stable")[:12]]
            idx = np.unique(np.r_[target, active])
            if not np.any(idx % d != target):
                continue
        design = np.column_stack([np.ones(len(t)), lagged[:, idx]])
        valid = np.isfinite(design).all(axis=1) & np.isfinite(outcome[:, target])
        X = design[valid]
        y = outcome[valid, target]
        if len(y) < max(32, len(idx) + 12):
            continue
        coeff, _, rank_fit, _ = np.linalg.lstsq(X, y, rcond=None)
        if rank_fit != X.shape[1]:
            continue
        var = np.sum((X @ coeff - y) ** 2) / (len(y) - rank_fit)
        covariance = np.diag(np.linalg.pinv(X.T @ X))[1:]
        for j in idx[
            np.abs(coeff[1:]) >= 4 * np.sqrt(np.maximum(var * covariance, 1e-18))
        ]:
            if j % d != target:
                result.add((int(j % d), target, int(j // d + 1)))
    return result


def systems(seed):
    rng = np.random.default_rng(int(seed, 16))
    for group in (
        "layered",
        "hidden",
        "serial",
        "scattered",
        "block_loss",
        "nonlinear",
    ):
        for _ in range(80):
            n = int(rng.integers(380, 681))
            x = rng.standard_t(7, size=(n, 10))
            if group == "serial":
                for t in range(1, n):
                    x[t] += 0.42 * x[t - 1]
            branches = [(0, 2), (0, 3), (1, 3), (1, 4), (2, 5), (3, 5), (4, 6)]
            if rng.random() < 0.5:
                branches.append((2, 3))
            edges = []
            for source, target in sorted(branches, key=lambda pair: pair[1]):
                lag = int(rng.integers(1, 7))
                reg = x[:-lag, source]
                if group == "nonlinear" and rng.random() < 0.4:
                    reg = np.tanh(reg * 1.5)
                x[lag:, target] += rng.choice([-1, 1]) * rng.uniform(0.5, 1.0) * reg
                edges.append((source, target, lag))
            visible = rng.permutation(np.arange(1 if group == "hidden" else 0, 10))
            if group == "scattered":
                x[rng.random(x.shape) < 0.045] = np.nan
            elif group == "block_loss":
                for column in range(x.shape[1]):
                    start = rng.integers(0, n - 66)
                    x[start : start + 66, column] = np.nan
            mapping = {int(node): i for i, node in enumerate(visible)}
            truth = {
                (mapping[u], mapping[v], lag)
                for u, v, lag in edges
                if u in mapping and v in mapping
            }
            yield group, x[:, visible], truth


def evaluate(seed):
    methods = ["g17", "conditioned", "full_var", "target_var", "sparse"]
    digests = {k: hashlib.sha256() for k in methods}
    inputs = hashlib.sha256()
    cpu = Counter()
    records = defaultdict(list)
    for family, x, truth in systems(seed):
        inputs.update(x.tobytes())
        start = time.process_time()
        result = discover_multilag_edges(x)
        old = {(u, v, h) for (u, v), lags in result.edge_lags.items() for h in lags}
        cost = time.process_time() - start
        cpu["g17"] += cost
        cpu["conditioned"] += cost
        predicted = {"g17": old}
        for name, fn in [
            ("conditioned", lambda data, prior=old: separated(data, prior)),
            ("full_var", full_var),
            ("target_var", lambda data: local_var(data, screen=False)),
            ("sparse", local_var),
        ]:
            start = time.process_time()
            predicted[name] = fn(x)
            cpu[name] += time.process_time() - start
        row = []
        for tag, found in predicted.items():
            digests[tag].update(str(sorted(found)).encode())
            row.append(
                [
                    int(found == truth),
                    len(found - truth),
                    len(truth - found),
                    len(found & truth),
                    int(not found),
                ]
            )
        for key in ("all", family):
            records[key].append(row)
    result = {}
    rng = np.random.default_rng(1718)
    for group, rows in records.items():
        arr = np.array(rows)
        delta = arr[:, -1:, 0] - arr[:, :-1, 0]
        draw = rng.integers(len(arr), size=(3000, len(arr)))
        result[group] = {
            "systems": len(arr),
            "scores": dict(zip(methods, arr.sum(axis=0).tolist(), strict=True)),
            "sparse_minus_reference_ci95": dict(
                zip(
                    methods[:-1],
                    np.quantile(delta[draw].mean(axis=1), [0.025, 0.975], axis=0)
                    .T.round(6)
                    .tolist(),
                    strict=True,
                )
            ),
        }
    return {
        "inputs": inputs.hexdigest(),
        "predictions": {k: v.hexdigest() for k, v in digests.items()},
        "cpu_s": cpu,
        "columns": ["exact", "extra", "missed", "true_positive", "empty"],
        "panels": result,
    }


if __name__ == "__main__":
    seed = json.loads((DOC / "sparse_delay_protocol.json").read_text())["seed"]
    (DOC / "sparse_delay.json").write_text(json.dumps(evaluate(seed), indent=2) + "\n")
