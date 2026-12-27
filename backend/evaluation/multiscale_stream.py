"""Prefix-invariant experimental features for scalar event-time streams."""

from __future__ import annotations

from numbers import Real

import numpy as np
from scipy.signal import lfilter


def ewma(x: np.ndarray, alpha: float) -> np.ndarray:
    """Initialize at first observation; no centered filters or backfilling."""
    x = np.asarray(x)
    if (
        x.ndim != 1
        or len(x) > 500000
        or x.dtype.kind not in "fiu"
        or not np.isfinite(x).all()
        or (x.size and np.max(np.abs(x.astype(float))) > 1e101)
        or not isinstance(alpha, Real)
        or isinstance(alpha, bool)
        or not 0 < alpha <= 1
    ):
        raise ValueError(
            "finite numeric sequence and smoothing factor in (0,1] required"
        )
    if not len(x):
        return x.copy()
    return lfilter([alpha], [1, alpha - 1], x, zi=[(1 - alpha) * x[0]])[0]


def _lag(x: np.ndarray, k: int) -> np.ndarray:
    idx = np.maximum(np.arange(len(x)) - k, 0)
    return x[idx]


def multiscale_features(values: np.ndarray) -> np.ndarray:
    """O(n) time and memory for offline batch replay; no future observation used.

    Reject overlarge arrays to avoid presenting an unbounded batch operation
    as a deployed stream service. Forecast-error scales use prior points.
    """
    raw = np.asarray(values)
    if raw.dtype.kind not in "fiu":
        raise ValueError("expected numeric telemetry")
    x = raw.astype(np.float64, copy=False)
    if (
        x.ndim != 1
        or not 1 <= x.size <= 500000
        or not np.isfinite(x).all()
        or np.max(abs(x)) > 1e100
    ):
        raise ValueError("expected 1..500000 finite bounded samples")
    columns = []
    delta = x - _lag(x, 1)
    for span in (8, 48, 288):
        alpha = 2 / (1 + span)
        base = _lag(ewma(x, alpha), 1)
        residual = x - base
        noise = np.maximum.reduce(
            [
                _lag(ewma(abs(residual), alpha), 1),
                0.001 * abs(base),
                np.full(len(x), 1e-9),
            ]
        )
        z = np.clip(residual / noise, -30, 30)
        d = np.clip(delta / noise, -30, 30)
        columns.extend(
            [abs(z), abs(d), ewma(abs(z), 0.16), abs(ewma(z, 0.12)), abs(ewma(z, 0.04))]
        )
    for period in (24, 288):
        delta = x - _lag(x, period)
        nominal = _lag(ewma(abs(delta), 0.02), 1)
        scale = np.maximum.reduce(
            [nominal, np.abs(_lag(x, period)) * 0.001, np.full(len(x), 1e-9)]
        )
        z = np.minimum(30, abs(delta) / scale)
        z[:period] = 0.0
        columns.extend([z, ewma(z, 0.1)])
    return np.column_stack(columns)


def prior_percentile(values: np.ndarray, lookback: int = 864) -> np.ndarray:
    """Rank each bounded probability against *prior* scores of this same asset.

    Midranks handle constant/tied values without converting flat lines into
    alerts. A bounded sorted list uses O(lookback) memory and O(lookback) time
    worst case per scalar insertion. This is an empirical rank, not a p-value.
    """
    from bisect import bisect_left, bisect_right, insort_right

    raw = np.asarray(values)
    if raw.dtype.kind not in "fiu":
        raise ValueError("expected numeric scores")
    arr = raw.astype(float, copy=False)
    if (
        arr.ndim != 1
        or len(arr) > 500000
        or not np.isfinite(arr).all()
        or np.any((arr < 0) | (arr > 1))
    ):
        raise ValueError("bounded probability vector required")
    if type(lookback) is not int or not 48 <= lookback <= 4096:
        raise ValueError("lookback must be an integer in [48,4096]")
    ordered = []
    result = np.full(len(arr), 0.5)
    for i, value in enumerate(arr):
        if len(ordered) >= 48:
            left, right = bisect_left(ordered, value), bisect_right(ordered, value)
            result[i] = (left + right + 1) / (2 * (len(ordered) + 1))
        if len(ordered) == lookback:
            ordered.pop(bisect_left(ordered, arr[i - lookback]))
        insort_right(ordered, value)
    return result
