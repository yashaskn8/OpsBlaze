"""Event-balanced model-conditional SMART likelihood ranking (offline research)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import numpy as np

from scripts import genesis18_backblaze_fit as fit

# Conventional reallocation, reported errors, pending/unrecoverable sectors,
# plus command timeout and interface CRC. Each channel has one joint factor to
# avoid counting its raw and derived lag observations independently.
CHANNELS = (0, 3, 8, 9, 4, 10)
STATES = 30
PRIOR_EXPOSURES = 50_000.0
POSITIVE_POOL = 8.0
NEGATIVE_POOL = 5_000.0
TEMPER = 1 / np.sqrt(len(CHANNELS) + 1)
CLIP = 4.0


@dataclass
class RiskTable:
    models: tuple
    base: float
    prior: np.ndarray
    global_log_ratio: np.ndarray
    model_log_ratio: np.ndarray

    def digest(self):
        h = hashlib.sha256(
            json.dumps([self.models, self.base], separators=(",", ":")).encode()
        )
        for a in (self.prior, self.global_log_ratio, self.model_log_ratio):
            h.update(np.asarray(a, dtype="<f8").tobytes())
        return h.hexdigest()


def states(d, rows):
    """Joint bins distinguish missing, reset, observed stable and actual increases."""
    ids, first, keys = fit._index(d)
    raw = d["raw"][rows][:, CHANNELS]
    # raw categories: missing, zero, one, 2-9, 10-99, >=100
    r = np.searchsorted([-0.5, 0.5, 1.5, 9.5, 99.5], raw, side="right")
    cur = np.log1p(np.maximum(raw, 0))
    available = np.zeros_like(raw, dtype=bool)
    decreased = np.zeros_like(available)
    max_growth = np.zeros_like(raw)
    for lag in (1, 3):
        wanted = keys[rows] - lag
        q = np.searchsorted(keys, wanted)
        ok = (keys[q] == wanted) & (q >= first[ids[rows]])
        older = d["raw"][q][:, CHANNELS]
        has = ok[:, None] & (raw >= 0) & (older >= 0)
        delta = cur - np.log1p(np.maximum(older, 0))
        available |= has
        decreased |= has & (delta < 0)
        max_growth = np.maximum(max_growth, np.where(has, delta, 0))
    # 0 missing, 1 reset/decrease only, 2 stable, 3 small increase, 4 large increase
    trend = np.where(
        ~available,
        0,
        np.where(
            max_growth >= np.log(2),
            4,
            np.where(max_growth > 0, 3, np.where(decreased, 1, 2)),
        ),
    )
    age = d["raw"][rows, 1]
    age_bin = np.searchsorted([-0.5, 1000, 10_000, 30_000, 50_000], age, side="right")
    return np.column_stack((r * 5 + trend, age_bin)).astype(np.int8)


def fit_table(d):
    pop = fit.cohort(d, 3)
    y = pop["target"]
    rows = pop["rows"]
    pos = y == 1
    ids = fit._index(d)[0]
    denominator = np.bincount(ids[rows[pos]], minlength=len(fit._index(d)[1]))
    # Each first failure contributes exactly one unit, rather than three votes.
    weights = np.ones(len(y))
    weights[pos] = 1 / denominator[ids[rows[pos]]]
    model = d["model"][rows]
    n = len(d["models"])
    global_counts = np.zeros((2, n))
    counts = np.zeros((2, n, len(CHANNELS) + 1, STATES))
    for i in range(0, len(y), 65536):
        sl = slice(i, i + 65536)
        admitted = y[sl] >= 0
        r = rows[sl][admitted]
        label = y[sl][admitted]
        md = model[sl][admitted]
        w = weights[sl][admitted]
        block = states(d, r)
        group = label.astype(np.int64) * n + md
        global_counts += np.bincount(group, weights=w, minlength=2 * n).reshape(2, n)
        for f in range(block.shape[1]):
            counts[:, :, f, :] += np.bincount(
                group * STATES + block[:, f], weights=w, minlength=2 * n * STATES
            ).reshape(2, n, STATES)
    total = global_counts.sum(axis=1)
    if min(total) <= 0:
        raise ValueError("both verified classes required")
    base = total[1] / total.sum()
    prior = (global_counts[1] + PRIOR_EXPOSURES * base) / (
        global_counts.sum(axis=0) + PRIOR_EXPOSURES
    )
    prior = np.log(prior / (1 - prior))
    pool = counts.sum(axis=1) + 0.5
    pool /= pool.sum(axis=-1, keepdims=True)
    alpha = np.array([NEGATIVE_POOL, POSITIVE_POOL])[:, None, None, None]
    cond = (counts + alpha * pool[:, None, :, :]) / (
        global_counts[:, :, None, None] + alpha
    )
    return RiskTable(
        tuple(d["models"]),
        float(np.log(base / (1 - base))),
        prior,
        np.clip(np.log(pool[1] / pool[0]), -CLIP, CLIP),
        np.clip(np.log(cond[1] / cond[0]), -CLIP, CLIP),
    )


def mapping(table, d):
    trained = {name: i for i, name in enumerate(table.models)}
    return np.array([trained.get(m, -1) for m in d["models"]], int)


def log_score(table, d, rows, lookup):
    binning = states(d, rows)
    md = lookup[d["model"][rows]]
    known = md >= 0
    score = np.full(len(rows), table.base)
    score[known] = table.prior[md[known]]
    for f in range(binning.shape[1]):
        weights = table.global_log_ratio[f, binning[:, f]].copy()
        weights[known] = table.model_log_ratio[md[known], f, binning[known, f]]
        score += TEMPER * weights
    return score
