"""Prefix-only seasonal and dispersion evidence plus asymmetric alert hysteresis."""

from __future__ import annotations

from numbers import Real

import numpy as np

from backend.evaluation.multiscale_stream import ewma, multiscale_features


def _scores(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values)
    if arr.ndim != 1 or arr.size > 500000 or arr.dtype.kind not in "fiu":
        raise ValueError("expected a bounded real probability vector")
    result = arr.astype(float, copy=False)
    if not np.isfinite(result).all() or np.any((result < 0) | (result > 1)):
        raise ValueError("score outside [0,1]")
    return result


def _real(x: float) -> bool:
    return isinstance(x, Real) and not isinstance(x, bool) and np.isfinite(x)


def regime_features(values: np.ndarray, times: np.ndarray) -> np.ndarray:
    """Completed observations only; timestamps are used for offsets, never as classifier IDs."""
    base = multiscale_features(values)
    x = np.asarray(values, dtype=float)
    t = np.asarray(times, dtype=float)
    if (
        t.shape != x.shape
        or not np.isfinite(t).all()
        or np.any(abs(t) > 1e12)
        or np.any(np.diff(t) < 0)
    ):
        raise ValueError("expected finite nondecreasing UTC time per value")
    cols = []
    for dur in (3600.0, 86400.0, 604800.0):
        # Last recorded observation not later than a wall-clock lag before now.
        # No interpolation with future samples; reject stale or missing reference.
        idx = t.searchsorted(t - dur, side="right") - 1
        valid = (idx >= 0) & ((t - t[np.maximum(idx, 0)]) <= 1.25 * dur)
        d = np.where(valid, x - x[np.maximum(idx, 0)], 0.0)
        n = np.maximum(
            np.r_[1e-9, ewma(abs(d), 0.02)[:-1]],
            np.maximum(1e-9, 0.001 * abs(x[np.maximum(idx, 0)])),
        )
        z = np.where(valid, np.clip(d / n, -25, 25), 0.0)
        cols.extend([abs(z), abs(ewma(z, 0.12)), valid.astype(float)])
    dx = abs(np.r_[0.0, np.diff(x)])
    # Regime changes can be changes of volatility or persistence without a
    # large one-point residual. Ratios are bounded even for quiet baselines.
    long = np.maximum(ewma(dx, 0.008), 1e-9)
    short = ewma(dx, 0.15)
    cols += [np.clip(np.log((short + 1e-9) / (long + 1e-9)), -12, 12)]
    for col in (0, 5, 10):
        z = base[:, col]
        cols += [ewma((z > 2).astype(float), 0.13), ewma((z > 3).astype(float), 0.035)]
    return np.column_stack([base, *cols])


def hysteresis(
    scores: np.ndarray, high: float, gap: float, confirmations: int
) -> np.ndarray:
    """Enter on consecutive highs; clear on two consecutive lows. Never backdate."""
    s = _scores(scores)
    if (
        s.ndim != 1
        or len(s) > 500000
        or not np.isfinite(s).all()
        or np.any((s < 0) | (s > 1))
        or not _real(high)
        or not _real(gap)
        or not 0 < high <= 1.01
        or not 0 <= gap <= 0.4
        or type(confirmations) is not int
        or confirmations not in (1, 2, 3)
    ):
        raise ValueError("invalid scores or state budget")
    ix = np.arange(len(s))

    def run(mask, n):
        last_break = np.maximum.accumulate(np.where(mask, -1, ix))
        return ix - last_break >= n

    up = run(s >= high, confirmations)
    down = run(s < high - gap, 2)
    return np.maximum.accumulate(np.where(up, ix, -1)) > np.maximum.accumulate(
        np.where(down, ix, -1)
    )


def joint_alert_state(
    scores: np.ndarray, active: float, impulse: float, confirmations: int, grace: int
) -> np.ndarray:
    """Two online paths: act immediately on a strong impulse, or confirm ordinary persistence.

    A finite release grace coalesces chatter. It consumes no future observations,
    inserts no alert before its trigger, and counts the entire grace as positive.
    """
    s = _scores(scores)
    if (
        s.ndim != 1
        or s.size > 500000
        or not np.isfinite(s).all()
        or np.any((s < 0) | (s > 1))
        or not _real(active)
        or not _real(impulse)
        or not 0 < active <= impulse <= 1.01
        or type(confirmations) is not int
        or confirmations not in (1, 2, 3, 4)
        or type(grace) is not int
        or not 0 <= grace <= 24
    ):
        raise ValueError("invalid dual-channel policy")
    ix = np.arange(s.size)
    last_break = np.maximum.accumulate(np.where(s >= active, -1, ix))
    confirmed = (ix - last_break >= confirmations) | (s >= impulse)
    latest = np.maximum.accumulate(np.where(confirmed, ix, -100))
    return ix - latest <= grace
