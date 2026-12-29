"""Offline, single-stream nearest-context forecasts with delayed feedback.

Compare same-phase windows using only aligned observations. Historical
continuations supply both a level and a change forecast. Their usefulness
relative to persistence and a weekly median is learned separately per horizon.
Keep the Genesis II empirical 90% residual rank to isolate the point change.
No formal coverage guarantee, external knowledge base or serving integration.

Research motivation: TS-RAG (NeurIPS 2025) and Frías & Martínez (IEEE Access,
doi:10.1109/ACCESS.2025.3525561). This is an independent numerical heuristic.
"""

from collections import deque
from dataclasses import dataclass, field
from statistics import median

from backend.evaluation.genesis2_online_raw import RawResidualRank
from backend.evaluation.genesis_adaptive_forecast import HORIZONS, _clip
from backend.security_forecasting import MAX_FORECAST_ABS

METHODS = ("analogue",)
_CYCLES = 28
_CONTEXT = 12


def _valid(value):
    return (
        type(value) in (float, int) and -MAX_FORECAST_ABS <= value <= MAX_FORECAST_ABS
    )


@dataclass
class _Horizon:
    pending: dict = field(default_factory=dict)
    errors: RawResidualRank = field(default_factory=RawResidualRank)
    loss: list = field(default_factory=lambda: [0.0] * 4)

    def mature(self, slot, actual):
        issued = self.pending.pop(slot, None)
        if issued is None or actual is None:
            return
        predictions, point = issued
        self.errors.observe(abs(actual - point))
        for i, p in enumerate(predictions):
            self.loss[i] = 0.98 * self.loss[i] + 0.02 * abs(actual - p)

    def issue(self, target, predictions, lower):
        # Relative recent MAE keeps the weighting independent of measurement units.
        scale = max(self.loss)
        weights = (
            [(0.05 + loss / scale) ** -4 for loss in self.loss] if scale else [1.0] * 4
        )
        point = sum(w * p for w, p in zip(weights, predictions, strict=True)) / sum(
            weights
        )
        point = _clip(point, lower)
        self.pending[target] = predictions, point
        return {"analogue": (point, *self.errors.interval(point, lower))}


class Forecaster:
    """One update per calendar slot, including explicit None for missing."""

    def __init__(self, *, period=24, lower=0.0):
        if type(period) is not int or not 2 <= period <= 168:
            raise ValueError("invalid period")
        if lower is not None and not _valid(lower):
            raise ValueError("invalid lower bound")
        self.period = period
        self.lower = lower
        self.history = deque(maxlen=_CYCLES * period + _CONTEXT)
        self.states = {h: _Horizon() for h in HORIZONS}
        self.n = 0

    def _matches(self, context):
        # Rank once for all horizons. A missing coordinate never counts as a
        # zero difference. Require at least half the observed query to match.
        matches = []
        for gap in range(self.period, len(self.history) - _CONTEXT + 1, self.period):
            differences = [
                current - previous
                for lag, current in context
                if (previous := self.history[-1 - lag - gap]) is not None
            ]
            if len(differences) >= 3 and 2 * len(differences) >= len(context):
                distance = sum(map(abs, differences)) / len(differences)
                matches.append((distance, gap, median(differences[:3])))
        return sorted(matches)

    def _predictions(self, h, matches, last):
        levels, adjusted, weekly = [], [], []
        for _, gap, offset in matches:
            # The continuation must already be observed even for periods < h.
            if gap < h or (target := self.history[-1 - gap + h]) is None:
                continue
            if len(levels) < 5:
                levels.append(target)
                adjusted.append(target + offset)
            if gap % (7 * self.period) == 0:
                weekly.append(target)
        level = median(levels) if levels else last
        shifted = median(adjusted) if adjusted else last
        week = median(weekly) if weekly else level
        return tuple(_clip(x, self.lower) for x in (last, level, shifted, week))

    def update(self, actual):
        if actual is not None and not _valid(actual):
            raise ValueError("invalid observation")
        slot = self.n
        for state in self.states.values():
            state.mature(slot, actual)
        self.history.append(actual)
        self.n += 1
        context = [
            (lag, value)
            for lag in range(min(_CONTEXT, self.n))
            if (value := self.history[-1 - lag]) is not None
        ]
        if not context or context[0][0] > 6:
            return {}
        matches = self._matches(context)
        return {
            h: state.issue(
                slot + h, self._predictions(h, matches, context[0][1]), self.lower
            )
            for h, state in self.states.items()
        }
