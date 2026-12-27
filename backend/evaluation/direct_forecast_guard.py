"""Experimental horizon-specific residual forecasting with a selective naive guard.

Operates on one chronological observable stream, never on labels from another
site. Matured history alone updates the direct model, comparator decisions and
empirical interval calibration. No execution or compromise authority.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math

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


@dataclass(slots=True)
class _Issued:
    target: int
    features: np.ndarray
    baseline: float
    scale: float
    choices: dict[str, float]
    point: float
    band: tuple[float, float] | None


@dataclass(slots=True)
class _Horizon:
    xtx: np.ndarray = field(default_factory=lambda: np.zeros((_DIM, _DIM)))
    xty: np.ndarray = field(default_factory=lambda: np.zeros(_DIM))
    trained: deque = field(default_factory=deque)
    comparisons: dict[str, deque] = field(
        default_factory=lambda: {arm: deque(maxlen=2 * _BLOCK) for arm in _ARMS}
    )
    residuals: deque = field(default_factory=lambda: deque(maxlen=48))
    pending: deque = field(default_factory=deque)
    alpha: float = 0.10

    def _learn(self, feature, response):
        if len(self.trained) == _TRAIN:
            old, value = self.trained.popleft()
            self.xtx -= np.outer(old, old)
            self.xty -= old * value
        self.trained.append((feature, response))
        self.xtx += np.outer(feature, feature)
        self.xty += feature * response

    def mature(self, origin, values):
        while self.pending and self.pending[0].target < origin:
            issued = self.pending.popleft()
            actual = values[issued.target]
            if actual is None:
                continue
            # Robust bounded response is only for ridge estimation; selection
            # and interval scoring retain actual physical forecast errors.
            response = max(-20.0, min(20.0, (actual - issued.baseline) / issued.scale))
            self._learn(issued.features, response)
            base_error = abs(actual - issued.baseline)
            for arm, point in issued.choices.items():
                self.comparisons[arm].append(
                    (issued.target, abs(actual - point), base_error)
                )
            self.residuals.append(actual - issued.point)
            if issued.band is not None:
                miss = int(not issued.band[0] <= actual <= issued.band[1])
                self.alpha = min(0.25, max(0.02, self.alpha + 0.04 * (0.10 - miss)))

    def ridge_change(self, feature):
        if len(self.trained) < 20:
            return None
        # Positive ridge term stabilizes the small bounded normal equations,
        # including collinear lag/availability contexts. No inverse allocation.
        try:
            coeff = np.linalg.solve(self.xtx + 2.0 * np.eye(_DIM), self.xty)
        except np.linalg.LinAlgError:
            return None
        change = float(feature @ coeff)
        return max(-6.0, min(6.0, change)) if math.isfinite(change) else None

    def choose(self, candidates, baseline, origin, horizon):
        ratios = []
        for key in candidates:
            comparisons = list(self.comparisons[key])
            # Both chronologically distinct past blocks must improve. This is
            # a conservative heuristic, not a statistical independence claim.
            if len(comparisons) < 2 * _BLOCK or origin - 1 - comparisons[-1][0] > max(
                3, horizon
            ):
                continue
            improved = True
            for rows in (comparisons[:_BLOCK], comparisons[_BLOCK:]):
                old = sum(r[2] for r in rows)
                new = sum(r[1] for r in rows)
                if old <= 0 or new > 0.95 * old:
                    improved = False
                    break
            if improved:
                ratios.append(
                    (
                        sum(r[1] for r in comparisons) / sum(r[2] for r in comparisons),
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
    states = {h: _Horizon() for h in dict.fromkeys(horizons)}
    n = len(values)
    start = max(1, n - _REPLAY)
    recent = deque(maxlen=24)
    for i in range(start - 1):
        if values[i] is not None:
            recent.append((i, values[i]))
    final = {}
    for origin in range(start, n + 1):
        v = values[origin - 1]
        if v is not None:
            recent.append((origin - 1, v))
        # Only observed time indices contribute to the scale. Carry-forward
        # is used exclusively as the explicitly named naive point comparator.
        valid = len(recent) >= 4 and origin - 1 - recent[-1][0] <= 6
        if valid:
            last_at, last = recent[-1]
            age = origin - 1 - last_at
            slopes = [
                abs(b[1] - a[1]) / (b[0] - a[0])
                for a, b in zip(recent, list(recent)[1:])
            ]
            scale = max(sum(slopes) / len(slopes), abs(last) * 0.001, 1e-9)
            baseline = _clip(last, lower, upper)
        for h, state in states.items():
            state.mature(origin, values)
            if not valid:
                if origin == n:
                    final[h] = {
                        "estimate": None,
                        "lower": None,
                        "upper": None,
                        "method": "abstained",
                        "calibration_samples": len(state.residuals),
                    }
                continue
            features, daily, weekly = _feature(
                values, origin, h, period, last, scale, age
            )
            alternatives = {}
            if daily is not None:
                alternatives["daily"] = _clip(daily, lower, upper)
            if weekly is not None:
                alternatives["weekly"] = _clip(weekly, lower, upper)
            change = state.ridge_change(features)
            if change is not None:
                alternatives["ridge"] = _clip(baseline + scale * change, lower, upper)
            method, point = state.choose(alternatives, baseline, origin, h)
            band = state.interval(point, lower, upper)
            if origin == n:
                final[h] = {
                    "estimate": point,
                    "lower": band[0] if band else None,
                    "upper": band[1] if band else None,
                    "method": method,
                    "calibration_samples": len(state.residuals),
                    "mature_training_rows": len(state.trained),
                    "last_observation_age": age,
                    "paired_support": {k: len(v) for k, v in state.comparisons.items()},
                }
            elif origin + h - 1 < n:
                state.pending.append(
                    _Issued(
                        origin + h - 1,
                        features,
                        baseline,
                        scale,
                        alternatives,
                        point,
                        band,
                    )
                )
    return final
