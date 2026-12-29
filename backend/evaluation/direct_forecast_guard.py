"""Experimental horizon-specific residual forecasting with a selective naive guard.

Operates on one chronological observable stream, never on labels from another
site. Matured history alone updates the direct model, comparator decisions and
empirical interval calibration. No execution or compromise authority.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from operator import itemgetter

import numpy as np

from backend.security_forecasting import (
    MAX_FORECAST_ABS,
    MAX_FORECAST_SLOTS,
    MAX_HORIZON,
)

_LAGS = (1, 3, 6, 12, 24)
_DIM = 2 + 2 * (len(_LAGS) + 2)
_TRAIN = 144
_REPLAY = 360
_BLOCK = 12
_ARMS = ("daily", "weekly", "ridge")
_PENALTY = 2.0 * np.eye(_DIM)
_PENALTY.flags.writeable = False
_ERROR = itemgetter(1)
_BASE_ERROR = itemgetter(2)


def _number(value):
    return (
        type(value) in (int, float) and -MAX_FORECAST_ABS <= value <= MAX_FORECAST_ABS
    )


def _clip(value, lower, upper):
    if lower is not None:
        value = max(lower, value)
    if upper is not None:
        value = min(upper, value)
    return float(value)


def _feature(values, origin, horizon, period, last, scale, age):
    # origin is the count of observable slots, not the timestamp of last
    # available value. Exact lag index must precede the forecast target and
    # be in the history prefix; missing is not a zero-valued observation.
    current_slot = origin - 1
    target = current_slot + horizon
    indices = [current_slot - i for i in _LAGS] + [target - period, target - 7 * period]
    vector = [1.0, age / 6]
    lagged = []
    for index in indices:
        value = values[index] if 0 <= index < origin else None
        lagged.append(value)
        vector.extend(
            (0.0, 0.0)
            if value is None
            else (max(-10.0, min(10.0, (value - last) / scale)), 1.0)
        )
    return np.array(vector, dtype=np.float64), lagged[-2], lagged[-1]


def _ridge_path(features: np.ndarray, origins: np.ndarray, horizon: int,
                responses: np.ndarray) -> list[float | None]:
    """Batch the same chronological ridge solves in bounded low-memory chunks.

    Rows correspond to increasing valid forecast origins. A label first becomes
    observable at its own origin + horizon. An unobserved target never trains.
    Maintains a single O(D^2) sliding-window Gram accumulator and solves in
    32-row chunks (~64 KiB scratch instead of ~3.8 MiB 4D allocation).
    """
    result: list[float | None] = [None] * len(features)
    observed = np.isfinite(responses)
    if not np.any(observed):
        return result
    arrivals = origins[observed] + horizon
    counts = np.searchsorted(arrivals, origins, side="right")
    active = np.flatnonzero(counts >= 20)
    if not len(active):
        return result
    x_obs = features[observed]
    xy_obs = x_obs * responses[observed, None]
    gram_xtx = np.zeros((_DIM, _DIM), dtype=np.float64)
    gram_xty = np.zeros(_DIM, dtype=np.float64)
    outer_buf = np.empty((_DIM, _DIM), dtype=np.float64)
    chunk_size = 32
    mat_chunk = np.empty((chunk_size, _DIM, _DIM), dtype=np.float64)
    rhs_chunk = np.empty((chunk_size, _DIM, 1), dtype=np.float64)
    cur_count = 0
    for start in range(0, len(active), chunk_size):
        batch = active[start:start + chunk_size]
        m = len(batch)
        for pos, idx in enumerate(batch):
            target_count = int(counts[idx])
            while cur_count < target_count:
                # Interleave eviction before admission in the exact online order.
                if cur_count >= _TRAIN:
                    old_x = x_obs[cur_count - _TRAIN]
                    np.outer(old_x, old_x, out=outer_buf)
                    gram_xtx -= outer_buf
                    gram_xty -= xy_obs[cur_count - _TRAIN]
                new_x = x_obs[cur_count]
                np.outer(new_x, new_x, out=outer_buf)
                gram_xtx += outer_buf
                gram_xty += xy_obs[cur_count]
                cur_count += 1
            np.add(gram_xtx, _PENALTY, out=mat_chunk[pos])
            rhs_chunk[pos, :, 0] = gram_xty
        mats = mat_chunk[:m]
        rhss = rhs_chunk[:m]
        try:
            coefficients = np.linalg.solve(mats, rhss)[:, :, 0]
        except np.linalg.LinAlgError:
            # A bad later system must not cancel an earlier usable forecast.
            coefficients = np.full((m, _DIM), np.nan)
            for pos in range(m):
                try:
                    coefficients[pos] = np.linalg.solve(mats[pos], rhss[pos, :, 0])
                except np.linalg.LinAlgError:
                    continue
        changes = np.einsum("ij,ij->i", features[batch], coefficients)
        for idx, ch in zip(batch, changes, strict=True):
            change = float(ch)
            if math.isfinite(change):
                result[idx] = max(-6.0, min(6.0, change))
    return result


@dataclass(slots=True)
class _Issued:
    target: int
    baseline: float
    choices: dict[str, float]
    point: float
    band: tuple[float, float] | None


@dataclass(slots=True)
class _Horizon:
    trained: deque = field(default_factory=lambda: deque(maxlen=_TRAIN))
    comparisons: dict[str, deque] = field(
        default_factory=lambda: {arm: deque(maxlen=2 * _BLOCK) for arm in _ARMS}
    )
    residuals: deque = field(default_factory=lambda: deque(maxlen=48))
    pending: deque = field(default_factory=deque)
    alpha: float = 0.10

    def mature(self, origin, values):
        while self.pending and self.pending[0].target < origin:
            issued = self.pending.popleft()
            actual = values[issued.target]
            if actual is None:
                continue
            self.trained.append(issued.target)
            base_error = abs(actual - issued.baseline)
            for arm, point in issued.choices.items():
                self.comparisons[arm].append(
                    (issued.target, abs(actual - point), base_error)
                )
            self.residuals.append(actual - issued.point)
            if issued.band is not None:
                miss = int(not issued.band[0] <= actual <= issued.band[1])
                self.alpha = min(0.25, max(0.02, self.alpha + 0.04 * (0.10 - miss)))

    def choose(self, candidates, baseline, origin, horizon):
        ratios = []
        for key in candidates:
            comparisons = self.comparisons[key]
            # Both chronologically distinct past blocks must improve. This is
            # a conservative heuristic, not a statistical independence claim.
            if len(comparisons) < 2 * _BLOCK or origin - 1 - comparisons[-1][0] > max(
                3, horizon
            ):
                continue
            history = list(comparisons)
            for rows in (history[:_BLOCK], history[_BLOCK:]):
                old = sum(map(_BASE_ERROR, rows))
                new = sum(map(_ERROR, rows))
                if old <= 0 or new > 0.95 * old:
                    break
            else:
                ratios.append(
                    (
                        sum(map(_ERROR, history)) / sum(map(_BASE_ERROR, history)),
                        key,
                    )
                )
        if not ratios:
            return "persistence", baseline
        _, key = min(ratios)
        return key, candidates[key]

    def interval(self, point, lower, upper):
        count = len(self.residuals)
        if count < 8:
            return None
        # Asymmetric empirical tails avoid multiplying near-zero historical
        # scales. All residuals come from earlier *issued selected* forecasts.
        # Finite-sample rank clipping is honest, not unconditional coverage.
        errors = sorted(self.residuals)
        lo = max(0, min(count - 1, math.floor(self.alpha / 2 * (count + 1)) - 1))
        hi = max(0, min(count - 1, math.ceil((1 - self.alpha / 2) * (count + 1)) - 1))
        return (
            _clip(point + min(0.0, errors[lo]), lower, upper),
            _clip(point + max(0.0, errors[hi]), lower, upper),
        )


def forecast_guarded_direct(
    values, *, horizons=(1, 3, 6), period=24, lower=None, upper=None
):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_FORECAST_SLOTS:
        raise ValueError("bounded positional history required")
    if any(x is not None and not _number(x) for x in values):
        raise ValueError("nonfinite or unrepresentable historical observation")
    if (
        not isinstance(horizons, (list, tuple))
        or not 1 <= len(horizons) <= MAX_HORIZON
        or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)
    ):
        raise ValueError("invalid bounded forecast horizons")
    if type(period) is not int or not 2 <= period <= 720:
        raise ValueError("invalid daily sampling period")
    if any(b is not None and not _number(b) for b in (lower, upper)) or (
        lower is not None and upper is not None and lower > upper
    ):
        raise ValueError("invalid forecast bounds")
    history = _origin_context(values, lower, upper)
    return {h: _replay_horizon(values, h, history, period, lower, upper)
            for h in dict.fromkeys(horizons)}


def _origin_context(values, lower, upper):
    n = len(values)
    start = max(1, n - _REPLAY)
    recent = deque(maxlen=24)
    slopes = deque(maxlen=23)
    history = []
    for origin, value in enumerate(values, 1):
        if value is not None:
            if recent:
                pos, previous = recent[-1]
                slopes.append(abs(value - previous) / (origin - pos))
            recent.append((origin, value))
        if origin < start or len(recent) < 4 or origin - recent[-1][0] > 6:
            continue
        pos, last = recent[-1]
        scale = max(sum(slopes) / len(slopes), abs(last) * 0.001, 1e-9)
        history.append((origin, last, scale, origin - pos, _clip(last, lower, upper)))
    return history


def _replay_horizon(values, h, history, period, lower, upper):
    n = len(values)
    state = _Horizon()
    inputs = []
    responses = np.full(len(history), np.nan)
    for i, (origin, last, scale, age, baseline) in enumerate(history):
        inputs.append(_feature(values, origin, h, period, last, scale, age))
        target = origin + h - 1
        if target < n and values[target] is not None:
            responses[i] = max(-20.0, min(20.0, (values[target] - baseline) / scale))
    if inputs:
        changes = _ridge_path(np.asarray([row[0] for row in inputs]),
                              np.asarray([row[0] for row in history]), h, responses)
    else:
        changes = []
    for context, (_, daily, weekly), change in zip(history, inputs, changes, strict=True):
        origin, _, scale, age, baseline = context
        state.mature(origin, values)
        alternatives = {}
        if daily is not None:
            alternatives["daily"] = _clip(daily, lower, upper)
        if weekly is not None:
            alternatives["weekly"] = _clip(weekly, lower, upper)
        if change is not None:
            alternatives["ridge"] = _clip(baseline + scale * change, lower, upper)
        method, point = state.choose(alternatives, baseline, origin, h)
        band = state.interval(point, lower, upper)
        if origin == n:
            return {
                "estimate": point,
                "lower": band[0] if band else None,
                "upper": band[1] if band else None,
                "method": method,
                "calibration_samples": len(state.residuals),
                "mature_training_rows": len(state.trained),
                "last_observation_age": age,
                "paired_support": {k: len(v) for k, v in state.comparisons.items()},
            }
        if origin + h - 1 < n:
            state.pending.append(_Issued(origin + h - 1, baseline, alternatives, point, band))
    state.mature(n, values)
    return {"estimate": None, "lower": None, "upper": None, "method": "abstained",
            "calibration_samples": len(state.residuals)}
