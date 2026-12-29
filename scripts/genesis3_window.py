"""Stateless direct hourly ridge forecasts on exactly 500 observed slots.

The 144 calibration errors at each horizon come from expanding, chronological
fits within the request. The 90% empirical band has no coverage guarantee.
Motivated by Ogut, Meyers & Boyd (2024) on multiperiodic load forecasts and
Hallberg Szabadvary (PMLR 230, 2024) on delayed multi-step calibration.
"""

import math

import numpy as np

HORIZONS = (1, 3, 6)
_CAL = 144
_ORIGINS = np.arange(168, 500)
_DAYS = _ORIGINS[:, None] - 24 * np.arange(1, 8)
_ANGLE = _ORIGINS[:, None] * (np.pi / 12) * np.arange(1, 4)


def _ridge(x, y, h):
    """Predict the last 144 observed targets and one live target."""
    # At row i the last usable label belongs to row i-h. Start with a
    # single matrix product, then add each newly observed row exactly once.
    start = len(y) - _CAL - h
    initial = x[:start]
    tail = x[start : len(y)]
    gram = tail[:, :, None] * tail[:, None, :]
    gram[0] += initial.T @ initial + 4 * np.eye(x.shape[1])
    np.cumsum(gram, axis=0, out=gram)
    rhs = tail * y[start:, None]
    rhs[0] += initial.T @ y[:start]
    np.cumsum(rhs, axis=0, out=rhs)
    # The intervening h-1 targets have yet to mature. Their origins are
    # excluded from calibration, but all observed labels train the live fit.
    gram[_CAL] = gram[-1]
    rhs[_CAL] = rhs[-1]
    beta = np.linalg.solve(gram[: _CAL + 1], rhs[: _CAL + 1, :, None])[..., 0]
    rows = np.r_[len(y) - _CAL : len(y), len(x) - 1]
    return np.einsum("ij,ij->i", x[rows], beta)


def _path(values, h):
    last = values[_ORIGINS]
    days = values[_DAYS]
    ramps = values[_DAYS + h] - days
    # Each scale uses only readings available at that particular origin.
    hours = np.lib.stride_tricks.sliding_window_view(values, 25)[144:]
    scale = np.maximum(0.05 * hours.mean(axis=1), np.abs(np.diff(hours)).mean(axis=1))
    scale = np.maximum(scale, 1e-200)
    recent = values[_ORIGINS[:, None] - [1, 2, 3, 6, 12]] - last[:, None]
    levels = days - last[:, None]
    weekly = [0, 1, 6]
    typical = np.median(ramps, axis=1)
    raw = np.column_stack(
        (recent, levels[:, weekly], ramps[:, weekly], levels.mean(axis=1), typical)
    )
    x = np.clip(raw, -12 * scale[:, None], 12 * scale[:, None]) / scale[:, None]
    x = np.column_stack((np.ones(len(x)), x, np.sin(_ANGLE), np.cos(_ANGLE)))
    # Shrink toward half a typical same-hour ramp, with a learned residual.
    prior = 0.5 * np.clip(typical, -12 * scale, 12 * scale)
    anchor = last + prior
    delta = values[168 + h :] - anchor[:-h]
    response = np.clip(delta, -12 * scale[:-h], 12 * scale[:-h]) / scale[:-h]
    changes = np.clip(_ridge(x, response, h), -12, 12)
    rows = np.r_[len(response) - _CAL : len(response), len(last) - 1]
    points = np.maximum(0, anchor[rows] + scale[rows] * changes)
    # Forecast hours where prior ramps disagreed receive more uncertainty.
    dispersion = np.median(np.abs(ramps - typical[:, None]), axis=1)
    return points, (scale + dispersion)[rows]


def _interval(values, h):
    points, spread = _path(values, h)
    errors = np.abs(values[-_CAL:] - points[:-1])
    # Bound the rescaling when activity resumes after a long zero run.
    ratios = spread[-1] / np.maximum(spread[:-1], spread[-1] / 2)
    scores = errors * np.maximum(0.5, ratios)
    rank = math.ceil(0.90 * (_CAL + 1)) - 1
    radius = np.partition(scores, rank)[rank]
    point = points[-1]
    return point, max(0.0, point - radius), point + radius


def forecast(values):
    """Return h -> (point, low, high) for a finite nonnegative hourly window."""
    if isinstance(values, np.ndarray):
        if values.shape != (500,) or values.dtype.kind not in "fiu":
            raise ValueError("expected one numeric series of 500 hourly values")
    elif not isinstance(values, (list, tuple)) or len(values) != 500:
        raise ValueError("expected 500 hourly values")
    elif any(
        isinstance(v, bool) or not isinstance(v, (float, int, np.floating, np.integer))
        for v in values
    ):
        raise ValueError("expected numeric observations")
    try:
        data = np.asarray(values, dtype=float)
    except OverflowError as exc:
        raise ValueError("unrepresentable observation") from exc
    if not np.isfinite(data).all() or data.min() < 0:
        raise ValueError("expected finite nonnegative observations")
    if data.min() == data.max():
        return {h: (float(data[0]),) * 3 for h in HORIZONS}
    # Fixed binary scaling preserves chronology and reserves headroom for
    # arithmetic near the float64 limit without consulting future maxima.
    unit = 65536.0
    data = data / unit
    ceiling = float(np.finfo(float).max) / unit
    return {
        h: tuple(float(min(v, ceiling)) * unit for v in _interval(data, h))
        for h in HORIZONS
    }
