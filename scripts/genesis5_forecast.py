"""Request-local, compact evaluation of the frozen Genesis IV hourly mixture.

This research implementation does not alter the installed forecast or its caps.
There is no cache, label store, conversation history, or persistent model. Inputs
must be 500 *observed* consecutive finalized hourly values; absent slots are
not zero. A raw numeric vector cannot itself certify that upstream contract.
"""

import numpy as np

from scripts.genesis3_window import HORIZONS, _ANGLE, _CAL, _DAYS
from scripts.genesis4_forecast import _combine

# Engineering block sizes, not fitted model parameters.
_BLOCK = 24
_ANALOG_BLOCK = 12
_HISTORY = 500
_FIRST = 168
_UNIT = 65536.0
_CEILING = np.finfo(float).max / _UNIT


def _ridge(x, y, h):
    """Expanding ridge without retaining O(calibration * features**2) Grams.

    For a block of matured design rows U and forecasts V, whiten the block
    against the preceding positive-definite ridge Gram G. With
    C C.T = I + U inv(G) U.T, z = solve(C, y-U beta) is a vector of
    orthogonalized innovations. The first k innovations give exactly the
    update using U[:k]. The lower triangular mask is the label-maturity
    boundary, *not* a restriction on which historical issues are scored.
    """
    end = len(y)
    start = end - _CAL - h
    initial = x[:start]
    gram = initial.T @ initial + 4 * np.eye(x.shape[1])
    rhs = initial.T @ y[:start]
    prediction = np.empty(_CAL + 1)
    for i in range(0, _CAL, _BLOCK):
        j = min(i + _BLOCK, _CAL)
        rows = x[start + i:start + j]
        labels = y[start + i:start + j]
        query = x[start + i + h:start + j + h]
        # One factorization serves the coefficient and the rank-b Gram update.
        solved = np.linalg.solve(gram, np.column_stack((rhs, rows.T)))
        beta, inverse_rows = solved[:, 0], solved[:, 1:]
        small = rows @ inverse_rows
        small.flat[::len(rows) + 1] += 1
        chol = np.linalg.cholesky(small)
        operands = np.column_stack((labels - rows @ beta, inverse_rows.T @ query.T))
        projected = np.linalg.solve(chol, operands)
        innovation, gain = projected[:, 0], projected[:, 1:]
        # column k may only use innovations 0...k, even if another forecast
        # in this batch happens to observe a later label.
        prediction[i:j] = query @ beta + innovation @ np.triu(gain)
        gram += rows.T @ rows
        rhs += rows.T @ labels
    # All observed labels may train the final issue, including the last h.
    left = start + _CAL
    gram += x[left:end].T @ x[left:end]
    rhs += x[left:end].T @ y[left:end]
    prediction[-1] = x[-1] @ np.linalg.solve(gram, rhs)
    return prediction


def _base(values):
    # Sliding *views*, not a materialized 332 x 24 adjacent-difference buffer.
    windows = np.lib.stride_tricks.sliding_window_view(values, 25)[144:]
    diffs = np.lib.stride_tricks.sliding_window_view(np.abs(np.diff(values)), 24)[144:]
    scale = np.maximum(1e-200, np.maximum(.05 * windows.mean(1), diffs.mean(1)))
    last = values[_FIRST:]
    x = np.empty((len(last), 20))
    x[:, 0] = 1.
    for j, lag in enumerate((1, 2, 3, 6, 12), 1):
        x[:, j] = values[_FIRST-lag:_HISTORY-lag] - last
    for j, lag in enumerate((24, 48, 168), 6):
        x[:, j] = values[_FIRST-lag:_HISTORY-lag] - last
    x[:, 12] = (values[_DAYS] - last[:, None]).mean(1)
    x[:, 14:17] = np.sin(_ANGLE)
    x[:, 17:20] = np.cos(_ANGLE)
    for col in (*range(1, 9), 12):
        np.clip(x[:, col], -12 * scale, 12 * scale, out=x[:, col])
        x[:, col] /= scale
    return x, scale


def _ridge_path(values, x, scale, h):
    last = values[_FIRST:]
    ramps = values[_DAYS + h] - values[_DAYS]
    typical = np.median(ramps, axis=1)
    for col, j in ((9, 0), (10, 1), (11, 6)):
        np.clip(ramps[:, j], -12 * scale, 12 * scale, out=x[:, col])
        x[:, col] /= scale
    x[:, 13] = np.clip(typical, -12 * scale, 12 * scale) / scale
    spread = scale + np.median(np.abs(ramps - typical[:, None]), axis=1)
    del ramps
    anchor = last + .5 * np.clip(typical, -12 * scale, 12 * scale)
    response = np.clip(values[_FIRST + h:] - anchor[:-h], -12 * scale[:-h], 12 * scale[:-h])
    response /= scale[:-h]
    rows = np.r_[len(response) - _CAL:len(response), len(last) - 1]
    change = np.clip(_ridge(x, response, h), -12, 12)
    return np.maximum(0, anchor[rows] + scale[rows] * change), spread[rows]


def _analog_indices(values):
    """Retrieve historical neighbors once, not once per horizon.

    Distances depend on past context only. Keep only the local top three,
    shifts and two weekly indices; no 145 x 14 x 7 cube survives the block.
    """
    first = _HISTORY - _CAL - max(HORIZONS)
    times = np.arange(first, _HISTORY)
    indices = np.empty((len(times), 3), dtype=np.intp)
    shifts = np.empty((len(times), 3))
    weekly_shift = np.empty(len(times))
    days = 24 * np.arange(1, 15)
    offsets = np.array((0, 1, 2, 3, 6, 9, 12))
    for i in range(0, len(times), _ANALOG_BLOCK):
        block = slice(i, i + _ANALOG_BLOCK)
        now = times[block]
        past = now[:, None] - days
        gap = values[now[:, None] - offsets][:, None, :] - values[past[:, :, None] - offsets]
        shift = np.median(gap[:, :, :3], axis=2)
        dist = .55 * np.abs(gap).mean(axis=2)
        gap -= shift[:, :, None]
        dist += .45 * np.abs(gap).mean(axis=2)
        best = np.argsort(dist, axis=1, kind="stable")[:, :3]
        indices[block] = np.take_along_axis(past, best, axis=1)
        shifts[block] = np.take_along_axis(shift, best, axis=1)
        weekly_shift[block] = shift[:, [6, 13]].mean(axis=1)
    return indices, shifts, weekly_shift


def _interval(values, x, scale, analog, h):
    direct, spread = _ridge_path(values, x, scale, h)
    origins = np.r_[np.arange(500 - _CAL - h, 500 - h), 499]
    rows = origins - (500 - _CAL - max(HORIZONS))
    indices, shifts, weekly_shift = analog
    level = values[indices[rows] + h]
    weekly = (values[origins - 168 + h] + values[origins - 336 + h]) * .5
    experts = np.maximum(0, np.column_stack((
        direct, values[origins], np.median(level, axis=1),
        np.median(level + shifts[rows], axis=1), weekly,
        weekly + weekly_shift[rows] / (1 + h / 6),
    )))
    targets = values[-_CAL:]
    points = _combine(origins, experts, targets, spread, h)
    spread = spread + np.median(np.abs(experts - points[:, None]), axis=1)
    ratio = spread[-1] / np.maximum(spread[:-1], spread[-1] / 2)
    errors = (targets - points[:-1]) * np.clip(ratio, .5, 2)
    k = int(.05 * (_CAL + 1)) - 1
    errors.partition((k, _CAL - k - 1))
    p = points[-1]
    return p, max(0, p + min(0, errors[k])), p + max(0, errors[-k-1])


def forecast(values):
    """Return empirical (point, lower, upper) at 1, 3 and 6 hourly steps."""
    if isinstance(values, np.ndarray):
        if values.shape != (_HISTORY,) or values.dtype.kind not in "fiu":
            raise ValueError("expected 500 numeric hourly observations")
    elif not isinstance(values, (list, tuple)) or len(values) != _HISTORY or any(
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
    scaled = data / _UNIT
    design, scale = _base(scaled)
    analog = _analog_indices(scaled)
    return {h: tuple(float(min(v, _CEILING)) * _UNIT for v in _interval(
        scaled, design, scale, analog, h
    )) for h in HORIZONS}
