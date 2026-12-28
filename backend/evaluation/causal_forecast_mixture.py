"""Experimental retrospective observable-metric forecasts.

Horizon-local causal expert mixing with actual gap ages, bounded history and
matured predictive residual calibration. Independent predictor, never used to
authorize an action or assert compromise; production incumbent unchanged.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass, field
from statistics import median

from backend.security_forecasting import (
    MAX_FORECAST_ABS,
    MAX_FORECAST_SLOTS,
    MAX_HORIZON,
)

MIN_OBS = 6
WINDOW = 96
MAX_PERIOD = 168
PRIORS = (0.55, 0.15, 0.15, 0.15)


def _valid_number(value):
    return (
        type(value) in (int, float) and -MAX_FORECAST_ABS <= value <= MAX_FORECAST_ABS
    )


def _project(value, lower, upper):
    if lower is not None:
        value = max(lower, value)
    if upper is not None:
        value = min(upper, value)
    return value


@dataclass(frozen=True, slots=True)
class _Context:
    last: float
    age: int
    slope: float
    scale: float
    level: float
    periodic: tuple[tuple[float, ...], ...]

    def forecasts(self, h, period):
        dt = self.age + h
        trend = self.last + self.slope * (1 - 0.85**dt) / 0.15
        shrink = 1 - 0.9**dt
        smooth = self.last + shrink * (self.level - self.last)
        phases = self.periodic[h % period]
        seasonal = self.last
        if len(phases) >= 2:
            # Preserve current level when history is sparse or shifted.
            seasonal = self.last + shrink * (median(phases) - self.last)
        return (self.last, trend, smooth, seasonal)


def _context(values, origin, period):
    lo = max(0, origin - max(WINDOW, period * 3))
    observed = [(i, values[i]) for i in range(lo, origin) if values[i] is not None]
    if len(observed) < MIN_OBS:
        return None
    last_at, last = observed[-1]
    age = origin - last_at - 1
    if age > 6:
        return None
    recent = observed[-20:]
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in itertools.pairwise(recent)]
    move = sum(abs(x) for x in slopes) / len(slopes)
    slope = max(-2 * move, min(2 * move, median(slopes)))
    level = median([v for _, v in observed[-12:]])
    scale = max(move, abs(last) * 1e-8, 1e-12)
    grouped = [[] for _ in range(period)]
    for i, value in observed:
        grouped[(i - origin + 1) % period].append(value)
    phases = tuple(tuple(series) for series in grouped)
    return _Context(last, age, slope, scale, level, phases)


@dataclass(slots=True)
class _ExpertState:
    errors: list[float] = field(default_factory=lambda: [1.0] * len(PRIORS))
    n: int = 0
    standardized_errors: deque = field(default_factory=lambda: deque(maxlen=48))
    calibration_scales: deque = field(default_factory=lambda: deque(maxlen=48))
    pending: deque = field(default_factory=deque)

    def mature(self, now, values):
        while self.pending and self.pending[0][0] < now:
            target, predictions, estimate, scale = self.pending.popleft()
            actual = values[target]
            if actual is None:
                continue
            self.n += 1
            for i, p in enumerate(predictions):
                loss = min(100.0, abs(actual - p) / scale)
                self.errors[i] = 0.94 * self.errors[i] + 0.06 * loss
            self.standardized_errors.append((actual - estimate) / scale)
            self.calibration_scales.append(scale)

    def adapted_errors(self, scale, *, recent=None):
        # A relative scale shift from a long constant/zero segment can make
        # old standardized residuals arbitrarily large. Recover physical
        # residuals and adapt with a bounded ratio; never erase a large error
        # just because an origin had near-zero variation.
        errors, scales = self.standardized_errors, self.calibration_scales
        if recent is not None:
            errors, scales = list(errors)[-recent:], list(scales)[-recent:]
        return [
            e * old * min(4.0, max(0.25, scale / old))
            for e, old in zip(errors, scales, strict=True)
        ]

    def predict(self, context, h, period, lower, upper):
        experts = tuple(_project(p, lower, upper) for p in context.forecasts(h, period))
        # Relative EWMA loss avoids a score scale tied to the physical units.
        weights = tuple(
            prior / (max(1e-8, e) + 0.25) ** 2
            for prior, e in zip(PRIORS, self.errors, strict=True)
        )
        estimate = sum(w * p for w, p in zip(weights, experts, strict=True)) / sum(
            weights
        )
        scale = context.scale * math.sqrt(context.age + h)
        support = len(self.standardized_errors)
        # Directional median bias correction is shrunk toward zero with few
        # matured outcomes; interval calibration still uses issued predictions.
        if support >= 8:
            center = (
                median(self.adapted_errors(scale, recent=12)) * support / (support + 16)
            )
            estimate = estimate + max(-2.0 * scale, min(2.0 * scale, center))
        estimate = _project(estimate, lower, upper)
        return experts, estimate, scale

    def interval(self, estimate, scale, lower, upper):
        residuals = self.adapted_errors(scale)
        n = len(residuals)
        if n < 8:
            return None
        errors = sorted(abs(e) for e in residuals)
        rank = min(n - 1, math.ceil(0.90 * (n + 1)) - 1)
        radius = errors[rank]
        # Respond to a recent scale shift without fitting the target.
        recent = sorted(abs(e) for e in list(residuals)[-8:])
        radius = max(radius, recent[-2])
        return _project(estimate - radius, lower, upper), _project(
            estimate + radius, lower, upper
        )


def forecast_mixture(
    values: list[float | None], *, horizons=(1, 3, 6), period=24, lower=None, upper=None
):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_FORECAST_SLOTS:
        raise ValueError("bounded history required")
    if any(v is not None and not _valid_number(v) for v in values):
        raise ValueError("unrepresentable observation")
    if (
        not isinstance(horizons, (list, tuple))
        or not 1 <= len(horizons) <= MAX_HORIZON
        or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)
    ):
        raise ValueError("invalid bounded horizons")
    if type(period) is not int or not 2 <= period <= MAX_PERIOD:
        raise ValueError("invalid bounded physical period")
    if any(b is not None and not _valid_number(b) for b in (lower, upper)) or (
        lower is not None and upper is not None and lower > upper
    ):
        raise ValueError("invalid physical bounds")
    states = {h: _ExpertState() for h in dict.fromkeys(horizons)}
    final = {}
    n = len(values)
    # Restrict recomputation budget, but earlier points may supply bounded
    # predictor context. Every update consumes mature observations only.
    for origin in range(max(MIN_OBS, n - WINDOW), n + 1):
        context = _context(values, origin, period)
        for h, state in states.items():
            state.mature(origin, values)
            if context is None:
                if origin == n:
                    final[h] = {
                        "estimate": None,
                        "lower": None,
                        "upper": None,
                        "calibration_samples": len(state.standardized_errors),
                    }
                continue
            experts, estimate, scale = state.predict(context, h, period, lower, upper)
            if origin == n:
                band = state.interval(estimate, scale, lower, upper)
                final[h] = {
                    "estimate": estimate,
                    "lower": band[0] if band else None,
                    "upper": band[1] if band else None,
                    "calibration_samples": len(state.standardized_errors),
                    "last_observation_age": context.age,
                }
            elif origin + h - 1 < n:
                state.pending.append((origin + h - 1, experts, estimate, scale))
    # Too short histories must still return a complete typed abstention roster.
    return {
        h: final.get(
            h,
            {"estimate": None, "lower": None, "upper": None, "calibration_samples": 0},
        )
        for h in states
    }
