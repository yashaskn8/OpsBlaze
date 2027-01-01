"""Offline falsification of a direct-only explanation. Never certifies edges."""

import hashlib
import json
import time
from collections import Counter, defaultdict

import numpy as np
from scipy.stats import chi2

from scripts.genesis18_delay import separated
from scripts.genesis18_hidden import DOC, fresh, visible


def twins(seed):
    """Same Gaussian observations, different response to shifting only X."""
    rng = np.random.default_rng(seed)
    h, e, f = rng.normal(size=(3, 641))
    x = 0.8 * h + 0.6 * e
    y = 0.6 * h[:-1] + 0.8 * f[1:]
    coefficient = 0.8 * 0.6
    # Orthogonality implies independence only under this joint Gaussian model.
    noise = (y - coefficient * x[:-1]) / np.sqrt(1 - coefficient**2)
    direct = coefficient * x[:-1] + np.sqrt(1 - coefficient**2) * noise
    return (
        np.column_stack([x[1:], y]),
        np.column_stack([x[1:], direct]),
        coefficient,
        0.0,
    )


def challenge_edges(x, edges, *, neighbors=True, ancestors=True):
    """Return disputed edges, never an identified hidden parent.

    Regress each response on its proposed lagged parents. Under a lagged linear
    feed-forward equation with independent additive disturbances, the residual
    should be orthogonal to shifted copies of a parent and to its own inputs.
    Account for serial covariance of moments with a Bartlett HAC estimate.
    """
    n = len(x)
    if n < 100 or not np.isfinite(x).all():
        return set()
    disputed = set()
    parents = defaultdict(list)
    for u, v, k in sorted(edges):
        parents[v].append((u, k))
    for v, cols in list(parents.items()):
        for u in sorted({u for u, k in cols}):
            lags = {k for w, k in cols if w == u}
            tests = {(u, k + s) for k in lags for s in (-1, 1)} if neighbors else set()
            if ancestors:
                tests.update(
                    (w, k + b) for w, b in parents.get(u, []) if w != v for k in lags
                )
            tests = sorted(tests - set(cols))[:10]
            if not tests:
                continue
            t = np.arange(max(k for _, k in cols + tests), n)
            if len(t) < max(80, 8 * (len(cols) + len(tests))):
                continue
            design = np.column_stack([np.ones(len(t)), *[x[t - k, i] for i, k in cols]])
            probes = np.column_stack([x[t - k, i] for i, k in tests])
            joint = np.column_stack([x[t, v], probes])
            coeff, _, rank, _ = np.linalg.lstsq(design, joint, rcond=None)
            if rank != design.shape[1]:
                continue
            residual = joint - design @ coeff
            moments = residual[:, 1:] * residual[:, :1]
            total = moments.sum(axis=0)
            moments -= moments.mean(axis=0)
            cov = moments.T @ moments
            width = int(len(t) ** (1 / 3))
            for lag in range(1, width + 1):
                cross = moments[lag:].T @ moments[:-lag]
                cov += (1 - lag / (width + 1)) * (cross + cross.T)
            if np.linalg.matrix_rank(cov) != len(tests):
                continue
            statistic = total @ np.linalg.solve(cov, total)
            # A screening rule only. Post-selection and misspecification prevent
            # interpreting the asymptotic tail area as a calibrated probability.
            if chi2.sf(statistic, len(tests)) < 0.01 / max(len(edges), 1):
                disputed.update((u, v, k) for k in lags)
    return disputed


def controls(seed, *, audit=False):
    rng = np.random.default_rng(int(seed, 16))
    for group in ("direct", "common", "both", "matched", "downstream_memory"):
        for _ in range(80):
            n = int(rng.integers(440, 820))
            x = rng.standard_t(7, (n, 7))
            rho = rng.uniform(-0.72, 0.72, 7)
            if group == "matched":
                rho[:3] = rho[0]
            raw = x.copy() if audit else None
            for t in range(1, n):
                x[t] += rho * x[t - 1]
            first, second = sorted(
                map(int, rng.choice(np.arange(1, 7), size=2, replace=False))
            )
            links = [(3, 1, 2), (4, 2, 3), (2, 5, 1), (1, 6, 2)]
            if group in ("common", "both", "matched"):
                links.extend([(0, 1, first), (0, 2, second)])
            if group in ("direct", "both", "downstream_memory"):
                links.append((1, 2, second - first))
            weighted = []
            for u, v, k in sorted(links, key=lambda a: a[1]):
                coefficient = rng.uniform(0.48, 0.94) * rng.choice([-1, 1])
                x[k:, v] += coefficient * x[:-k, u]
                weighted.append((u, v, k, coefficient))
            if group == "downstream_memory":
                for t in range(1, n):
                    x[t, 2] += 0.6 * x[t - 1, 2]
            keep = rng.permutation(np.arange(1, 7))
            ix = {j: i for i, j in enumerate(keep)}
            truth = {(ix[u], ix[v], k) for u, v, k in links if u}
            row = (group, x[:, keep], truth, x[:, 0])
            yield (*row, (raw, rho, weighted, keep)) if audit else row


def evaluate(seed):
    digest = hashlib.sha256()
    data = hashlib.sha256()
    cpu = Counter()
    table = defaultdict(list)

    def grade(group, x, truth, z):
        start = time.process_time()
        base = visible(x)
        cpu["base"] += time.process_time() - start
        start = time.process_time()
        filtered = separated(x, base)
        cpu["fork_extra"] += time.process_time() - start
        start = time.process_time()
        challenged = challenge_edges(x, base)
        cpu["guard_extra"] += time.process_time() - start
        start = time.process_time()
        augmented = visible(x, z)
        cpu["revealed"] += time.process_time() - start
        data.update(x.tobytes())
        data.update(z.tobytes())
        row = []
        for i, found in enumerate((base, filtered, base - challenged, augmented)):
            digest.update(str(sorted(found)).encode())
            row.append(
                [
                    int(found == truth),
                    len(found - truth),
                    len(truth - found),
                    len(challenged) if i == 2 else 0,
                ]
            )
        table[group].append(row)
        if group != "historical":
            table["all_new"].append(row)

    old = json.loads((DOC / "innovation_protocol.json").read_text())
    for group, x, truth, (full, _, _) in fresh(old["seed"], audit=True):
        if group == "hidden":
            grade("historical", x, truth, full[:, 0])
    for item in controls(seed):
        grade(*item)
    rng = np.random.default_rng(1804)
    results = {}
    for key, rows in table.items():
        a = np.array(rows)
        delta = a[:, 2, 0] - a[:, 0, 0]
        ci = np.quantile(
            delta[rng.integers(len(a), size=(4000, len(a)))].mean(axis=1),
            [0.025, 0.975],
        )
        results[key] = {
            "n": len(rows),
            "scores": dict(
                zip(
                    ["base", "fork", "guard", "revealed"],
                    a.sum(axis=0).tolist(),
                    strict=True,
                )
            ),
            "guard_gain_ci95": ci.tolist(),
        }
    a, b, do_x, do_null = twins(431)
    return {
        "columns": ["exact", "extra", "missed", "challenged"],
        "panels": results,
        "cpu_s": cpu,
        "input_sha256": data.hexdigest(),
        "prediction_sha256": digest.hexdigest(),
        "twins": {
            "max_absolute_difference": float(np.max(np.abs(a - b))),
            "direct_response": do_x,
            "common_response": do_null,
            "identical_rankings": visible(a) == visible(b),
        },
    }


if __name__ == "__main__":
    config = json.loads((DOC / "hidden_guard_protocol.json").read_text())
    (DOC / "hidden_guard.json").write_text(
        json.dumps(evaluate(config["seed"]), indent=2) + "\n"
    )
