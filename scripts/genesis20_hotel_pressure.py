"""Research-only permutation-equivariant per-service pressure contrasts.

Same 20 allow-listed cgroup channels as the locked incumbent. No service
identifiers, node placements, stressors, filenames, or event timing inputs.
"""

from __future__ import annotations

import warnings

import numpy as np

FEATURES = (
    "IPC",
    "core_bound",
    "backend_bound",
    "cycles",
    "LLC_MPKI",
    "L1_miss_rate",
    "L2_miss_rate",
    "LLC_miss_rate",
    "LLC_replacements",
    "DRAM_read_BW",
    "DRAM_write_BW",
    "memory_bound",
    "memory_load_latency",
    "cpu_migrations",
    "scheduler_delay",
    "run_queue_length",
    "context_switches",
    "instructions",
    "cpu_utilization",
    "task_clock",
)
GROUPS = (
    (0, 1, 2),
    (4, 5, 6, 7),
    (9, 10, 11, 12),
    (13, 14, 15, 16),
    (3, 8, 17, 18, 19),
)
COST = (3, 8, 9, 10, 16, 18, 19)


def ranks(a):
    """Signed midrank relative to contemporaneous peers, ignoring unobserved pairs."""
    a = np.asarray(a, dtype=float)
    finite = np.isfinite(a)
    n = finite.sum(axis=0)
    left, right = a[:, None], a[None, :]
    valid = finite[:, None] & finite[None, :]
    wins = ((left > right) & valid).sum(axis=1) - ((left < right) & valid).sum(axis=1)
    return np.divide(
        wins, np.maximum(1, n - 1), where=finite, out=np.full(a.shape, np.nan)
    )


def features(ref, x):
    """Return signed and unsigned service × feature shifts, plus evidence mask."""
    ref, x = np.asarray(ref, dtype=float), np.asarray(x, dtype=float)
    if (
        ref.ndim != 3
        or x.ndim != 3
        or ref.shape[:2] != x.shape[:2]
        or ref.shape[1] != len(FEATURES)
        or not 4 <= x.shape[0] <= 256
        or not 3 <= ref.shape[2] <= 4096
        or not 3 <= x.shape[2] <= 4096
    ):
        raise ValueError("service x 20 counter x time arrays required")

    def clean(y):
        mask = np.isfinite(y)
        return np.where(
            mask & (mask.sum(-1, keepdims=True) * 2 >= y.shape[-1]), y, np.nan
        )

    ref, x = clean(ref), clean(x)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        a = np.nanquantile(ref, [0.2, 0.5, 0.8], axis=2)
        b = np.nanquantile(x, [0.2, 0.5, 0.8], axis=2)
        mid = np.abs(a[1])
        population_floor = 0.03 * np.nanmedian(mid, axis=0)
        unit = np.maximum(np.maximum(mid, population_floor), 1e-8)
        change = np.arcsinh(b / unit) - np.arcsinh(a / unit)
        # Distinguish slowdown and cache/scheduling pressure from work volume.
        # Do not divide rates by zero or interpret idle as infinite pressure.
        change[:, :, list(COST)] -= change[:, :, [17]]
        center = change[1]
        tail = change[2] - change[0]
        # IPC down can mean more cycles for the same issued instruction.
        center[:, 0] *= -1
        contrasts = np.concatenate(
            (ranks(center), ranks(tail), ranks(np.abs(center))), axis=1
        )
        groups = np.column_stack(
            [np.nanmedian(ranks(center)[:, list(g)], axis=1) for g in GROUPS]
        )
        admissible = np.isfinite(groups).sum(axis=1) >= 3
        hand = np.nanmean(groups[:, :4], axis=1)
        hand[~admissible] = np.nan
    return np.nan_to_num(contrasts), admissible, hand


def fit(cases):
    """Regularized, equal-placement-weight support contrasts on development data.

    cases: (feature matrix, observable-row mask, binary memberships, group key).
    Only the evaluator has identities; inputs used in scoring never include keys.
    Healthy rows calibrate set decisions separately and are not treated as roots.
    """
    blocks = {}
    for m, valid, y, group in cases:
        y = np.asarray(y, dtype=bool)
        pos, neg = y & valid, ~y & valid
        if not pos.any() or not neg.any():
            continue
        # Equal positive and negative mass per incident, independent of cardinality.
        w = 0.5 * pos / pos.sum() + 0.5 * neg / neg.sum()
        centered = m - w @ m
        gram = centered.T @ (centered * w[:, None])
        target = centered.T @ ((2 * y.astype(float) - 1) * w)
        blocks.setdefault(group, []).append((gram, target))
    if len(blocks) < 2:
        raise ValueError("at least two observable development layouts required")
    gram = np.mean(
        [np.mean([v[0] for v in vs], axis=0) for vs in blocks.values()], axis=0
    )
    target = np.mean(
        [np.mean([v[1] for v in vs], axis=0) for vs in blocks.values()], axis=0
    )
    return np.linalg.solve(gram + np.eye(len(target)) * 0.5, target)


def score(m, valid, w):
    return np.where(valid, m @ w, np.nan)


def select(s, threshold):
    # Never promote an arbitrary member of a tied cluster. Return *all* services
    # above the learned cut; cardinality is not supplied or capped at 1/2.
    s = np.asarray(s, dtype=float)
    finite = np.isfinite(s)
    if finite.sum() < 4 or np.ptp(s[finite]) <= 1e-12:
        return np.zeros(s.shape, dtype=bool)
    return finite & (s > threshold)
