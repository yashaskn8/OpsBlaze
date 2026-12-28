"""Research-only standalone execution of the frozen Genesis I online_raw arm.

Reuse identical causal feature preparation. Eliminate unused research arms and
maintain rolling empirical residual rank incrementally. No changes to weights,
experts, maturity, uncertainty level, window, missingness policy or defaults.
"""
from __future__ import annotations

from bisect import bisect_left, insort
from collections import deque
from dataclasses import dataclass, field
import math

from backend.evaluation.genesis_adaptive_forecast import (
    ALPHA,
    HORIZONS,
    WINDOW,
    AdaptiveForecaster,
    _clip,
)


@dataclass(slots=True)
class RawResidualRank:
    """Keep exactly the latest WINDOW measured absolute residuals in two orders."""

    chronological: deque = field(default_factory=deque)
    ordered: list = field(default_factory=list)

    def observe(self, error):
        if len(self.chronological) == WINDOW:
            evicted = self.chronological.popleft()
            self.ordered.pop(bisect_left(self.ordered, evicted))
        self.chronological.append(error)
        insort(self.ordered, error)

    def interval(self, point, lower):
        n = len(self.ordered)
        if n < 24:
            return None, None
        radius = self.ordered[max(0, min(n-1, math.ceil((1-ALPHA)*(n+1))-1))]
        return _clip(point-radius, lower), point+radius


@dataclass(slots=True)
class StandaloneHorizon:
    horizon: int
    seasonal_naive: bool = False
    online: list = field(default_factory=lambda: [1.0]*5)
    residuals: RawResidualRank = field(default_factory=RawResidualRank)
    pending: deque = field(default_factory=deque)

    def mature(self, slot, y):
        while self.pending and self.pending[0][0] <= slot:
            target, experts, scale, point = self.pending.popleft()
            if slot != target:
                raise AssertionError("chronological target maturity required")
            if y is None:
                continue
            if not self.seasonal_naive:
                for j, x in enumerate(experts):
                    e = abs(y-x)/scale
                    self.online[j] = 0.97*self.online[j]+0.03*min(20.0, e)
            self.residuals.observe(abs(y-point))

    def forecast(self, origin, experts, scale, lower):
        if self.seasonal_naive:
            # Same daily candidate and missing-slot fallback as the frozen
            # expert roster, but no online weighting.
            point = experts[1]
            name = "seasonal_naive"
        else:
            best = min(self.online)
            weights = [math.exp(-2.0*(v-best)) for v in self.online]
            den = sum(weights)
            point = sum(w*p for w,p in zip(weights,experts,strict=True))/den
            name = "online_raw"
        lo, hi = self.residuals.interval(point,lower)
        self.pending.append((origin+self.horizon-1,experts,scale,point))
        return {name:(point,lo,hi)}


class StandaloneOnlineRaw(AdaptiveForecaster):
    """Single retained arm, with exact frozen feature/update semantics."""

    def __init__(self, *, period=24, freeze_at, lower=0.0, seasonal_naive=False):
        super().__init__(period=period,freeze_at=freeze_at,lower=lower)
        # Public update and validation are inherited; only the horizon-specific
        # research roster is replaced, not the observable inputs.
        self.states = {h:StandaloneHorizon(h,seasonal_naive) for h in HORIZONS}
