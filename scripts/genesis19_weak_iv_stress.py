"""Paired development stress; use fixed design, do not modify frozen estimator."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import NormalDist

import numpy as np
from scipy.signal import lfilter

from scripts.genesis19_instrument import InstrumentContract, assess_edge

DESIGN = Path("docs/engineering/genesis_xix/causal_weak_iv_design.json")


def wald(x, y, z):
    x = x - x.mean()
    y = y - y.mean()
    z = z - z.mean()
    den = z @ x
    b = (z @ y) / den
    e = z * (y - b * x)
    e -= e.mean()
    n = len(e)
    width = int(n ** (1 / 3))
    cov = e @ e
    for k in range(1, width + 1):
        cov += 2 * (1 - k / (width + 1)) * (e[k:] @ e[:-k])
    half = NormalDist().inv_cdf(0.995) * np.sqrt(max(cov, 0.0)) / abs(den)
    return [[float(b - half), float(b + half)]]


def stats(intervals, beta):
    inside = any(
        (l is None or l <= beta) and (h is None or beta <= h) for l, h in intervals
    )
    finite = len(intervals) == 1 and None not in intervals[0]
    code = None
    if finite:
        l, h = intervals[0]
        code = (
            1
            if l > 0.15
            else -1
            if h < -0.15
            else 0
            if -0.15 <= l and h <= 0.15
            else None
        )
    return dict(
        contains_true=int(inside),
        unbounded_or_noninterval=int(not finite),
        issued=int(code is not None),
        wrong=int(code is not None and code != np.sign(beta)),
    )


def evaluate():
    spec = json.loads(DESIGN.read_text())
    rng = np.random.default_rng(spec["seed"])
    c = InstrumentContract(
        "preassigned signed upstream",
        "development two-state query",
        1,
        2,
        True,
        True,
        True,
        True,
        True,
    )
    groups = []
    all_rows = []
    for n in spec["sample_sizes"]:
        for pi in spec["first_stage_loadings"]:
            for rho in spec["endogeneity_correlations"]:
                cell = {
                    "n_samples": n,
                    "first_stage": pi,
                    "rho": rho,
                    "members": spec["repetitions_per_cell"],
                    "ar": Counter(),
                    "wald": Counter(),
                }
                for i in range(spec["repetitions_per_cell"]):
                    beta = spec["direct_effects_alternating"][i % 2]
                    z, u, v = lfilter(
                        [1.0], [1.0, -0.4], rng.standard_t(7, (3, n + 64)), axis=1
                    )[:, 64:]
                    x = pi * z + u
                    y = beta * x + rho * u + np.sqrt(1 - rho * rho) * v
                    a = assess_edge(x, y, instrument=z, contract=c)
                    ar = stats(a["effect_set"], beta)
                    wd = stats(wald(x, y, z), beta)
                    cell["ar"].update(ar)
                    cell["wald"].update(wd)
                    all_rows.append((pi, ar["contains_true"] - wd["contains_true"]))
                groups.append(cell)
    deltarng = np.random.default_rng(190022)
    intervals = {}
    for pi in spec["first_stage_loadings"]:
        deltas = np.asarray([d for p, d in all_rows if p == pi])
        # Paired descriptive system-resampling interval; not external coverage.
        draws = deltas[deltarng.integers(len(deltas), size=(4000, len(deltas)))].mean(
            axis=1
        )
        intervals[str(pi)] = np.quantile(draws, [0.025, 0.975]).tolist()
    return dict(
        design_sha256=hashlib.sha256(DESIGN.read_bytes()).hexdigest(),
        candidate_sha256=hashlib.sha256(
            Path("scripts/genesis19_instrument.py").read_bytes()
        ).hexdigest(),
        score_delta_ci95_by_first_stage=intervals,
        cells=groups,
    )


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True, indent=2))
