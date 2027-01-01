"""Outcome-budgeted offline reliability under drift. The last block is scoring only."""

import hashlib
import json
import math
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.special import expit, logit, logsumexp

from backend.investigator.calibration import fit_concept_shift_calibrator

BUDGETS = (0, 25, 50, 100, 200, 500)
FAMILIES = ("covariate", "prior", "affine", "smooth", "discontinuous", "rare")
DOC = Path("docs/engineering/genesis_xviii")


def transport(fit_p, labels, query_p):
    """Average local log odds corrections over partitions by integrated likelihood."""
    if not len(labels):
        return query_p.copy()
    nodes, weights = np.polynomial.hermite.hermgauss(21)
    logw = np.log(weights / np.sqrt(np.pi))
    z = logit(np.clip(fit_p, 1e-10, 1 - 1e-10))
    q = logit(np.clip(query_p, 1e-10, 1 - 1e-10))
    sign = 1 - 2 * labels.astype(float)
    models = [query_p]
    evidence = [-np.logaddexp(0, sign * z).sum()]
    for cells in (1, 2, 4, 8, 16):
        cut = np.quantile(fit_p, np.arange(1, cells) / cells)
        group = np.searchsorted(cut, fit_p)
        dest = np.searchsorted(cut, query_p)
        offsets = nodes * np.sqrt(2) * 1.25
        ll = -np.logaddexp(0, sign[:, None] * (z[:, None] + offsets))
        logmass = np.broadcast_to(logw, (cells, len(nodes))).copy()
        np.add.at(logmass, group, ll)
        lognorm = logsumexp(logmass, axis=1)
        posterior = np.exp(logmass - lognorm[:, None])
        models.append((posterior[dest] * expit(q[:, None] + offsets)).sum(axis=1))
        evidence.append(lognorm.sum())
    return np.average(models, weights=np.exp(evidence - logsumexp(evidence)), axis=0)


def split_indices(x, budget, quantile):
    reserve = budget // 5
    fit = budget - reserve
    ref = np.arange(len(x) - reserve, len(x))
    if not quantile or not fit:
        return np.arange(fit), ref
    # Uniform draw in each quantile via the original random arrival order.
    bins = np.array_split(np.argsort(x[:-100]), fit)
    return np.sort([b.min() for b in bins]), ref


def measure(p, y, ref, yr):
    rank = math.ceil(0.9 * (len(yr) + 1))
    scores = np.where(yr == 1, 1 - ref, ref)
    threshold = 1.0 if rank > len(yr) else np.sort(scores)[rank - 1]
    pos, neg = 1 - p <= threshold, p <= threshold
    grid = np.minimum((p * 15).astype(int), 14)
    ece = np.abs(np.bincount(grid, weights=p - y, minlength=15)).sum() / len(y)
    err = [abs((p[g] - y[g]).mean()) for g in np.array_split(np.argsort(p), 5)]
    return np.array(
        [
            np.mean((p - y) ** 2),
            -np.mean(np.log(np.maximum(np.where(y == 1, p, 1 - p), 1e-15))),
            ece,
            max(err),
            np.mean(((p >= 0.9) & (y == 0)) | ((p <= 0.1) & (y == 1))),
            np.mean(np.where(y == 1, pos, neg)),
            np.mean(pos ^ neg),
            np.mean(~(pos | neg)),
        ]
    )


def population(rng, family):
    def scores(n):
        return rng.standard_t(5, n) * 1.25 - 0.5

    x = scores(1800)
    y = rng.binomial(1, expit(x))
    z = scores(3400)
    direction = rng.choice([-1, 1])
    if family == "prior":
        a = scores(32000)
        b = rng.binomial(1, expit(a))
        keep = rng.random(len(b)) < np.where(b == int(direction > 0), 1.0, 0.23)
        return x, y, a[keep][:3400], b[keep][:3400]
    if family == "covariate":
        z = z + direction * rng.exponential(0.85, len(z))
        t = z
    elif family == "smooth":
        t = z + direction * 2.1 * np.cos(1.8 * z + rng.uniform(-1, 1))
    elif family == "discontinuous":
        t = z + direction * np.where(z < rng.uniform(-0.9, 0.9), 1.8, -1.8)
    elif family == "affine":
        t = z * rng.uniform(0.35, 1.8) + direction
    elif family == "rare":
        t = 0.7 * z - 4.7
    else:
        raise ValueError(family)
    return x, y, z, rng.binomial(1, expit(t))


def run(seed):
    rng = np.random.default_rng(int(seed, 16))
    columns = [
        "brier",
        "nll",
        "ece15",
        "max_quintile_gap",
        "high_error_fraction",
        "coverage",
        "singleton",
        "empty",
    ]
    methods = ("g14", "g14_stratified", "local", "local_stratified")
    records = defaultdict(list)
    cpu = defaultdict(float)
    digest = hashlib.sha256()
    for family in FAMILIES:
        for _ in range(24):
            x, y, t, v = population(rng, family)
            pool, target = t[:1400], t[1400:]
            assert len(target) == 2000
            base = fit_concept_shift_calibrator(x, y).predict_array(t)
            for budget in BUDGETS:
                values = []
                for name in methods:
                    start = time.process_time()
                    fit, ref = split_indices(pool, budget, name.endswith("stratified"))
                    idx = np.r_[ref, 1400:3400]
                    if name.startswith("local"):
                        pred = transport(base[fit], v[fit], base[idx])
                    else:
                        pred = fit_concept_shift_calibrator(
                            x, y, t[fit], v[fit]
                        ).predict_array(t[idx])
                    cpu[name] += time.process_time() - start
                    digest.update(pred.tobytes())
                    values.append(
                        measure(pred[len(ref) :], v[1400:], pred[: len(ref)], v[ref])
                    )
                for key in (family, "all"):
                    records[key, budget].append(values)
        print(family, flush=True)
    out = {}
    for (key, budget), rows in records.items():
        a = np.array(rows)
        diff = a[:, 3] - a[:, 0]
        ci = np.quantile(
            diff[rng.integers(len(a), size=(2000, len(a)))].mean(axis=1),
            [0.025, 0.975],
            axis=0,
        )
        out.setdefault(key, {})[budget] = {
            "means": dict(zip(methods, a.mean(axis=0).round(6).tolist(), strict=True)),
            "local_stratified_minus_g14_ci95": ci.round(6).tolist(),
        }
    return {
        "columns": columns,
        "results": out,
        "cpu_s_excluding_shared_source_fit": cpu,
        "prediction_sha256": digest.hexdigest(),
        "systems_per_family": 24,
        "scored_per_system": 2000,
    }


if __name__ == "__main__":
    (DOC / "calibration.json").write_text(
        json.dumps(
            run(
                json.loads(Path(".venv/g18/seeds.json").read_text())[
                    "calibration_xviii1"
                ]
            ),
            sort_keys=True,
        )
        + "\n"
    )
