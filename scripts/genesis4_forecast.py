"""Stateless direct and analogue ensemble for exactly 500 observed hourly totals."""

import numpy as np

from scripts.genesis3_window import _CAL, HORIZONS, _path


def _experts(values, origins, h, ridge):
    # Every prior continuation and every comparison context ended before issue.
    past = origins[:, None] - 24 * np.arange(1, 15)
    offsets = np.array([0, 1, 2, 3, 6, 9, 12])
    current = values[origins[:, None] - offsets]
    previous = values[past[:, :, None] - offsets]
    gaps = current[:, None, :] - previous
    shifts = np.median(gaps[:, :, :3], axis=2)
    distance = .55 * np.mean(np.abs(gaps), axis=2)
    distance += .45 * np.mean(np.abs(gaps - shifts[:, :, None]), axis=2)
    closest = np.argsort(distance, axis=1, kind="stable")[:, :3]
    continuation = values[past + h]
    level = np.take_along_axis(continuation, closest, axis=1)
    adjusted = level + np.take_along_axis(shifts, closest, axis=1)
    week = [6, 13]
    weekly = np.mean(continuation[:, week], axis=1)
    shifted_week = weekly + np.mean(shifts[:, week], axis=1) / (1 + h / 6)
    return np.maximum(0, np.column_stack((
        ridge, values[origins], np.median(level, axis=1), np.median(adjusted, axis=1),
        weekly, shifted_week,
    )))


def _combine(origins, experts, targets, scale, h):
    """Average experts by rolling horizon-specific losses with matured labels."""
    errors = np.abs(targets[:, None] - experts[:-1])
    loss = np.minimum(errors, 8 * scale[:-1, None]) / scale[:-1, None]
    sums = np.vstack((np.zeros(experts.shape[1]), np.cumsum(loss, axis=0)))
    end = np.searchsorted(origins[:-1] + h, origins, side="right")
    start = np.maximum(0, end - 96)
    # Two pseudo-observations temper winner selection at the beginning.
    risk = (.3 + sums[end] - sums[start]) / (2 + end - start)[:, None]
    weights = ((.025 + risk.min(axis=1, keepdims=True)) / (.025 + risk)) ** 4
    weights /= weights.sum(axis=1, keepdims=True)
    return (weights * experts).sum(axis=1)


def _interval(values, h):
    direct, scale = _path(values, h)
    origins = np.r_[np.arange(500 - _CAL - h, 500 - h), 499]
    targets = values[-_CAL:]
    experts = _experts(values, origins, h, direct)
    points = _combine(origins, experts, targets, scale, h)
    signed_errors = targets - points[:-1]
    # Local disagreement is known at issue time. Bound scale transport to
    # avoid multiplying old zero-period residuals by an unbounded ratio.
    dispersion = np.median(np.abs(experts - points[:, None]), axis=1)
    spread = scale + dispersion
    ratio = spread[-1] / np.maximum(spread[:-1], spread[-1] / 2)
    adjusted = signed_errors * np.clip(ratio, .5, 2)
    # Finite sample tail ranks for a nominal central 90% interval.
    k = int(.05 * (_CAL + 1)) - 1
    tails = np.partition(adjusted, (k, _CAL - k - 1))
    point = points[-1]
    return point, max(0, point + min(0, tails[k])), point + max(0, tails[-k - 1])


def forecast(values):
    """Return horizon -> (point, lower, upper) using only this request."""
    if isinstance(values, np.ndarray):
        if values.shape != (500,) or values.dtype.kind not in "fiu":
            raise ValueError("expected one numeric series of 500 hourly values")
    elif not isinstance(values, (list, tuple)) or len(values) != 500 or any(
        isinstance(v, bool) or not isinstance(v, (float, int, np.integer, np.floating))
        for v in values
    ):
        raise ValueError("expected 500 numeric hourly observations")
    try:
        data = np.asarray(values, dtype=float)
    except OverflowError as exc:
        raise ValueError("unrepresentable observation") from exc
    if not np.isfinite(data).all() or data.min() < 0:
        raise ValueError("expected finite nonnegative observations")
    if data.min() == data.max():
        return {h: (float(data[0]),) * 3 for h in HORIZONS}
    # Fixed binary rescaling leaves headroom for all sums and calibration
    # arithmetic. Only the final representable endpoint is saturated.
    unit = 65536.0
    scaled = data / unit
    ceiling = float(np.finfo(float).max) / unit
    return {
        h: tuple(float(min(x, ceiling)) * unit for x in _interval(scaled, h))
        for h in HORIZONS
    }
