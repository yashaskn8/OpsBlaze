"""Offline direct forecasts of hourly changes, with separate delayed feedback.

Fit exponentially discounted ridge regressions on recent changes, prior daily
and weekly trajectories, and calendar phase. Calibrate empirical 90% radii on
past absolute errors divided by the error scale known at issue time. Coverage
is a target, without a guarantee under drift or dependent samples.

Motivation: Ogut, Meyers & Boyd (2024) on multiperiodic load regression and
Hallberg Szabadvary (PMLR 230, 2024) on horizon-specific delayed calibration.
"""

from collections import deque
from math import cos, sin, tau

import numpy as np

from backend.evaluation.direct_forecast_guard import _number
from backend.evaluation.genesis2_online_raw import RawResidualRank
from backend.evaluation.genesis_adaptive_forecast import HORIZONS, _clip

METHODS = ("direct",)
_LAGS = (1, 2, 3, 6, 12, 24)
_CYCLES = (1, 2, 7, 14, 21, 28)
_DIM = 2 + len(_LAGS) + 2 * len(_CYCLES) + 8 + 7
_RIDGE = 4.0 * np.eye(_DIM)


def _change(value, reference, scale):
    return max(-20.0, min(20.0, (value - reference) / scale))


class _Horizon:
    def __init__(self, period):
        self.pending = {}
        self.gram = np.zeros_like(_RIDGE)
        self.rhs = np.zeros(_DIM)
        self.decay = 0.5 ** (1 / (28 * period))
        self.errors = RawResidualRank()
        self.recent = 0.0
        self.phase = [0.0] * period

    def mature(self, slot, actual):
        issued = self.pending.pop(slot, None)
        if issued is None or actual is None:
            return
        x, last, scale, point, spread = issued
        self.gram *= self.decay
        self.gram += np.outer(x, x)
        self.rhs *= self.decay
        self.rhs += x * _change(actual, last, scale)
        error = abs(actual - point)
        self.errors.observe(error / spread)
        i = slot % len(self.phase)
        self.recent += 0.05 * (error - self.recent)
        self.phase[i] += 0.1 * (error - self.phase[i])

    def issue(self, target, x, last, scale, lower):
        coefficients = np.linalg.solve(self.gram + _RIDGE, self.rhs)
        point = _clip(last + scale * float(x @ coefficients), lower)
        # Blend local volatility and hour-specific difficulty. The floor keeps
        # normalized scores defined on a flat stream and during cold start.
        spread = 0.25 * scale + 0.5 * self.recent + self.phase[target % len(self.phase)]
        self.pending[target] = x, last, scale, point, spread
        _, rank = self.errors.interval(0.0, None)
        if rank is None:
            return {"direct": (point, None, None)}
        radius = rank * spread
        return {"direct": (point, _clip(point - radius, lower), point + radius)}


class Forecaster:
    """Consume one observation per slot. Abstain after six consecutive gaps."""

    def __init__(self, *, period=24, lower=0.0):
        if type(period) is not int or not 2 <= period <= 168:
            raise ValueError("invalid period")
        if lower is not None and not _number(lower):
            raise ValueError("invalid lower bound")
        self.period = period
        self.lower = lower
        self.history = deque(maxlen=max(_CYCLES) * period + 1)
        self.states = {h: _Horizon(period) for h in HORIZONS}
        self.n = 0
        self.step = 0.0

    def _lag(self, lag):
        return self.history[-1 - lag] if 0 <= lag < len(self.history) else None

    def update(self, actual):
        """Return point and bounds per horizon. Bounds require 24 observed targets."""
        if actual is not None and not _number(actual):
            raise ValueError("invalid observation")
        slot = self.n
        for state in self.states.values():
            state.mature(slot, actual)
        if actual is not None and self.history and self.history[-1] is not None:
            self.step += 0.02 * (abs(actual - self.history[-1]) - self.step)
        self.history.append(actual)
        self.n += 1
        for age in range(7):
            if (last := self._lag(age)) is not None:
                break
        else:
            return {}

        scale = max(0.05 * abs(last), self.step, 1e-12)
        base = [1.0, age / 6]
        for lag in _LAGS:
            value = self._lag(lag)
            base.append(0.0 if value is None else _change(value, last, scale))
        result = {}
        for h, state in self.states.items():
            target = slot + h
            features = base.copy()
            for cycles in _CYCLES:
                gap = cycles * self.period
                past = self._lag(gap)
                future = self._lag(gap - h)
                # A missing pair contributes no evidence about the past ramp.
                level = 0.0 if past is None else _change(past, last, scale)
                ramp = (
                    0.0
                    if past is None or future is None
                    else _change(future, past, scale)
                )
                features.extend((level, ramp))
            angle = tau * (target % self.period) / self.period
            for k in range(1, 5):
                features.extend((sin(k * angle), cos(k * angle)))
            weekday = target // self.period % 7
            features.extend(float(day == weekday) for day in range(7))
            result[h] = state.issue(target, np.array(features), last, scale, self.lower)
        return result
