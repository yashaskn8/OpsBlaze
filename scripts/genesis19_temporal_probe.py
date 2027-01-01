"""Offline, conditional comparison of two temporal mechanisms on a proposed chain.

Compares first two impulse-response coefficients at each measurement. No graph
discovery, imputed observations, causal certificates or operational side effects.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ProbeResult:
    preference: str
    reason: str
    observed_pairs: tuple = ()
    tail_contrasts: tuple = ()
    intervals: tuple = ()


def chain_probe(
    data,
    source,
    focal,
    child,
    lag_in,
    lag_out,
    *,
    assumptions_verified=False,
    timestamps=None,
    sample_period=1.0,
):
    """Require an externally documented chain and exogenous source.

    assumptions_verified is an eligibility input, not proof: it denotes
    independently supplied synchronization, exogenous single path/no child
    memory, stable mechanism and noninformative missingness. A preference
    remains a comparative data fit, even if the caller sets it true.
    """
    if assumptions_verified is not True:
        return ProbeResult("unresolved", "scope_not_established")
    x = np.asarray(data, dtype=float)
    if x.ndim != 2 or not 1 <= len(x) <= 20000 or not 3 <= x.shape[1] <= 128:
        raise ValueError("expected a bounded telemetry table")
    channels = (source, focal, child)
    if (
        not all(
            isinstance(c, (int, np.integer)) and 0 <= c < x.shape[1] for c in channels
        )
        or len(set(channels)) != 3
    ):
        raise ValueError("source, focal and child must be distinct observed channels")
    if not all(
        isinstance(k, (int, np.integer)) and 1 <= k <= 32 for k in (lag_in, lag_out)
    ):
        raise ValueError("expected two declared positive lags, at most 32 ticks")
    if not np.isfinite(sample_period) or sample_period <= 0:
        raise ValueError("expected finite positive sample period")
    n = len(x)
    if timestamps is None:
        ticks = np.arange(n)
    else:
        times = np.asarray(timestamps, dtype=float)
        if (
            times.shape != (n,)
            or not np.isfinite(times).all()
            or (np.diff(times) <= 0).any()
        ):
            raise ValueError("expected finite increasing timestamps")
        grid = (times - times[0]) / sample_period
        if np.max(grid) > 1e12 or np.max(np.abs(grid - np.rint(grid))) > 1e-6:
            return ProbeResult("unresolved", "off_grid_timestamps")
        ticks = np.rint(grid).astype(np.int64)
        if np.any(np.diff(ticks) <= 0):
            return ProbeResult("unresolved", "duplicate_tick")
    mapping = {int(t): i for i, t in enumerate(ticks)}

    def lag_view(v, offset):
        # Unobserved tick remains missing, never silently shifted to next row.
        indices = np.array([mapping.get(int(t) + offset, n) for t in ticks])
        return np.r_[v, np.nan][indices]

    src = x[:, source]
    train_end = n // 3
    history = np.column_stack([np.ones(n), *[lag_view(src, -k) for k in range(1, 4)]])
    train = np.isfinite(np.column_stack([src, history])).all(axis=1) & (
        np.arange(n) < train_end
    )
    if train.sum() < 40:
        return ProbeResult("unresolved", "insufficient_source_training")
    best = None
    for p in range(4):
        design = history[train, : p + 1]
        beta, _, rank, _ = np.linalg.lstsq(design, src[train], rcond=None)
        if rank < design.shape[1]:
            continue
        err = src[train] - design @ beta
        value = train.sum() * np.log(max(float(np.mean(err**2)), 1e-16)) + (
            1 + p
        ) * np.log(train.sum())
        if best is None or value < best[0]:
            best = value, p, beta
    if best is None:
        return ProbeResult("unresolved", "degenerate_source")
    _, p, beta = best
    innovation = src - history[:, : p + 1] @ beta
    design = []
    for c, k in zip(channels, (0, lag_in, lag_in + lag_out), strict=True):
        y0, y1 = lag_view(x[:, c], k), lag_view(x[:, c], k + 1)
        ok = (
            np.isfinite(y0)
            & np.isfinite(y1)
            & np.isfinite(innovation)
            & (np.arange(n) >= train_end)
        )
        # Center each pair using its own available origins; preserve both
        # counts and sums so the bootstrap recenters within each resample.
        i = np.where(ok, innovation, 0.0)
        y0 = np.where(ok, y0, 0.0)
        y1 = np.where(ok, y1, 0.0)
        design.append(np.column_stack([ok, i, y0, y1, i * y0, i * y1]))
    moments = np.hstack(design)[train_end:]
    width = max(8, int(round(len(moments) ** (1 / 3))), lag_in + lag_out + 2)
    blocks = np.add.reduceat(
        moments, np.arange(0, len(moments), width), axis=0
    ).reshape(-1, 3, 6)
    counts = tuple(int(v) for v in blocks[:, :, 0].sum(axis=0))
    if min(counts) < 64 or len(blocks) < 12:
        return ProbeResult("unresolved", "insufficient_observed_pairs", counts)
    rng = np.random.default_rng(93419)
    weights = rng.multinomial(len(blocks), np.full(len(blocks), 1 / len(blocks)), 512)
    totals = np.concatenate(
        [
            blocks.sum(axis=0)[None, :, :],
            (weights @ blocks.reshape(len(blocks), -1)).reshape(-1, 3, 6),
        ]
    )
    nn = totals[:, :, 0]
    cov = totals[:, :, 4:6] - totals[:, :, 1:2] * totals[:, :, 2:4] / np.maximum(
        nn[:, :, None], 1
    )
    q = np.quantile(cov[1:, :, 0], [0.01, 0.99], axis=0)
    if np.any(q[0] * q[1] <= 0) or np.any(np.abs(cov[:, :, 0]) < 1e-12):
        return ProbeResult("unresolved", "weak_or_missing_impulse", counts)
    tails = cov[:, :, 1] / cov[:, :, 0]
    # Focal excess relative to source. At child, test equality with either
    # source tail (export-only) or focal tail (physical persistence).
    contrast = np.stack(
        [
            tails[:, 1] - tails[:, 0],
            tails[:, 2] - tails[:, 0],
            tails[:, 2] - tails[:, 1],
        ],
        axis=1,
    )
    ci = np.quantile(contrast[1:], [0.025, 0.975], axis=0).T
    excludes = ci[:, 0] * ci[:, 1] > 0
    pref = (
        "physical_state"
        if excludes[0] and excludes[1] and not excludes[2]
        else "observation_filter"
        if excludes[0] and excludes[2] and not excludes[1]
        else "unresolved"
    )
    return ProbeResult(
        pref,
        "conditional_tail_comparison",
        counts,
        tuple(map(float, contrast[0])),
        tuple(tuple(map(float, row)) for row in ci),
    )
