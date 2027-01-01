"""Declared population moment-bound stress with no real sensor calibration claim."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis21_moment_bounds import identify


def controls(seed=104279, count=80):
    rng = np.random.default_rng(seed)
    for _ in range(count):
        p = 3
        loads = rng.uniform(0.4, 0.9, p) * rng.choice([-1, 1], p)
        H = rng.uniform(0.65, 1.2, p)
        var = float(rng.uniform(0.65, 1.2))
        G = np.zeros((p + 1, p + 1))
        G[0, 0] = var + np.dot(H, loads**2)
        G[0, 1:] = G[1:, 0] = H * loads
        G[1:, 1:] = np.diag(H)
        nuisance = rng.uniform(0.45, 0.9, p) * rng.choice([-1, 1], p)
        cancel = -np.dot(H * loads, nuisance) / G[0, 0]
        for group in (
            "direct",
            "common_only",
            "cancellation",
            "overlapping",
            "weak_proxy",
            "unmodeled_bounded",
            "large_correlated_error",
            "tight_calibration",
        ):
            true = G.copy()
            effect = float(rng.choice([-1, 1]) * rng.uniform(0.28, 0.85))
            if group == "common_only":
                effect = 0.0
            elif group == "cancellation":
                effect = float(cancel)
            coeff = np.r_[effect, nuisance]
            E = np.full(true.shape, 0.0001)
            e = np.full(len(coeff), 0.012)
            # Calibrated envelope of residual cross-proxy moment error.
            E[1:, 1:] = 0.025
            if group == "overlapping":
                # Independent hidden disturbances can be linearly mixed by
                # measured channels, and their proxy errors overlap.
                T = np.eye(p + 1)
                T[1, 2] = 0.45
                T[2, 3] = 0.3
                true = T @ true @ T.T
                E[1:, 1:] = 0.045
            elif group == "weak_proxy":
                T = np.eye(p + 1)
                T[2, 2] = 0.035
                true = T @ true @ T.T
                E[1:, 1:] = 0.1
            elif group == "unmodeled_bounded":
                # Includes residual RHS moment error from an omitted driver;
                # externally justified bound required. Without it no claims.
                e[:] = 0.2
            elif group == "large_correlated_error":
                E[1:, 1:] = 0.4
            elif group == "tight_calibration":
                E[1:, 1:] = 0.002
                e[:] = 0.001
            sym = rng.uniform(-1, 1, true.shape)
            sym = np.triu(sym)
            sym = sym + np.triu(sym, 1).T
            S = true + sym * E * 0.999
            r = true @ coeff + rng.uniform(-0.999, 0.999, len(coeff)) * e
            yield group, S, r, E, e, coeff


def nominal(S, r, margin=0.1):
    c = np.linalg.solve(S, r)
    return tuple((float(x), float(x)) for x in c)


def scalar_bound(S, r, E, e):
    # Fully informed conventional uniform enclosure using the infinity norm.
    # Lab comparator only; unlike candidate, floating error isn't verified.
    R = np.linalg.inv(S)
    c = R @ r
    K = np.abs(R) @ E
    q = float(K.sum(axis=1).max())
    if np.linalg.eigvalsh(S).min() <= 0 or q >= 1:
        return ((None, None),) * len(c)
    d = np.abs(R) @ (e + E @ np.abs(c) + np.abs(r - S @ c))
    width = float(d.max()) / (1 - q) + 1e-9
    return tuple((float(x - width), float(x + width)) for x in c)


def summarize(intervals, truth, margin=0.1):
    lo, hi = intervals[0]
    actual = float(truth[0])
    if lo is None or hi is None:
        return {
            "bounded": 0,
            "contains": 1,
            "correct": 0,
            "wrong": 0,
            "undetermined": 1,
            "wrong_excluded": 0,
        }
    status = (
        1
        if lo > margin
        else -1
        if hi < -margin
        else 0
        if lo >= -margin and hi <= margin
        else None
    )
    target = 1 if actual > margin else -1 if actual < -margin else 0
    contains = int(lo <= actual <= hi)
    return {
        "bounded": 1,
        "contains": contains,
        "correct": int(status == target),
        "wrong": int(status is not None and status != target),
        "undetermined": int(status is None),
        "wrong_excluded": 1 - contains,
    }


def evaluate():
    rows = defaultdict(list)
    for g, S, r, E, e, y in controls():
        bounded = identify(S, r, E, e, margin=0.1)
        methods = {
            "nominal": nominal(S, r),
            "infinity_bound": scalar_bound(S, r, E, e),
            "componentwise_exact_checked": bounded.intervals,
        }
        rows[g].append(
            {
                "scores": {name: summarize(out, y) for name, out in methods.items()},
                "center": S.tolist(),
                "rhs": r.tolist(),
                "gram_error": E.tolist(),
                "rhs_error": e.tolist(),
                "truth": y.tolist(),
                "candidate_interval": bounded.intervals,
                "candidate_status": bounded.statuses,
            }
        )
    summary = {
        g: {
            k: {m: sum(row["scores"][k][m] for row in rr) for m in rr[0]["scores"][k]}
            for k in rr[0]["scores"]
        }
        for g, rr in rows.items()
    }
    return {
        "scope": "developer authored exact moment model, not actual operational calibration",
        "counts": {k: len(v) for k, v in rows.items()},
        "summary": summary,
        "rows": rows,
    }


if __name__ == "__main__":
    path = Path("docs/engineering/genesis_xxi/moment_bounds_dev.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    values = evaluate()
    # Full per-case receipts, one logical row per line.
    head = {k: v for k, v in values.items() if k != "rows"}
    blocks = [
        f"    {json.dumps(k)}: [\n"
        + ",\n".join("      " + json.dumps(row, separators=(",", ":")) for row in rr)
        + "\n    ]"
        for k, rr in values["rows"].items()
    ]
    path.write_text(
        json.dumps(head, indent=2)[:-2]
        + ',\n  "rows": {\n'
        + ",\n".join(blocks)
        + "\n  }\n}\n"
    )
