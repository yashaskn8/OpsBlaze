"""Research-only prequential expert forecasts and bounded adaptive intervals.

Each estimate is recorded before its outcome. Only a subsequent observed target
can update a model or interval. Missing calendar slots advance time but never train.
This tests learning from measured telemetry, not security labels or action authority.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
from statistics import median

ALPHA = 0.10
WINDOW = 96
GAMMAS = (0.005, 0.02, 0.08)
HORIZONS = (1, 3, 6)
POINTS = ("persistence", "frozen", "periodic", "equal", "online")
METHODS = POINTS + ("online_raw", "online_aci", "online_adaptive")


def _clip(x, lower):
    return max(lower, x) if lower is not None else x


def _quantile(values, alpha):
    """Finite empirical upper-rank estimate; capped, not a coverage guarantee."""
    if not values:
        return None
    a = sorted(values)
    return a[max(0, min(len(a)-1, math.ceil((1-alpha) * (len(a)+1))-1))]


def _score(y, lo, hi):
    return hi-lo + 20 * max(lo-y, y-hi, 0.0)


@dataclass
class Interval:
    kind: str
    scores: deque = field(default_factory=lambda: deque(maxlen=WINDOW))
    alpha: list = field(default_factory=lambda: [ALPHA] * len(GAMMAS))
    risk: list = field(default_factory=lambda: [1.0] * len(GAMMAS))

    def issue(self, point, scale, lower):
        """Return interval and shadow expert intervals used only at maturity."""
        if len(self.scores) < 24:
            return None, None, ()
        if self.kind not in {"aci", "adaptive"}:
            radius = _quantile(self.scores, ALPHA)
            if self.kind == "normalized":
                radius *= scale
            return _clip(point-radius, lower), point+radius, ()
        candidates = []
        for a in self.alpha:
            radius = _quantile(self.scores, a) * scale
            candidates.append((_clip(point-radius, lower), point+radius))
        if self.kind == "aci":
            lo, hi = candidates[1]
        else:
            # Select a weighted *interval* by prior proper interval losses.
            # This bounded exponentially weighted blend is inspired by, not an
            # implementation or theoretical guarantee of, Gibbs & Candes (2024).
            best = min(self.risk)
            weights = [math.exp(-min(50.0, 0.25*(v-best))) for v in self.risk]
            den = sum(weights)
            lo = sum(w*c[0] for w, c in zip(weights, candidates, strict=True))/den
            hi = sum(w*c[1] for w, c in zip(weights, candidates, strict=True))/den
        return lo, hi, tuple(candidates)

    def observe(self, y, point, scale, candidates):
        error = abs(y-point)
        self.scores.append(error if self.kind == "raw" else error/scale)
        for j, (lo, hi) in enumerate(candidates):
            miss = not lo <= y <= hi
            self.alpha[j] = max(0.005, min(0.30, self.alpha[j]+GAMMAS[j]*(ALPHA-miss)))
            loss = min(100.0, _score(y, lo, hi)/scale)
            self.risk[j] = 0.97*self.risk[j]+0.03*loss


@dataclass
class Horizon:
    horizon: int
    period: int
    freeze_at: int
    recent: deque = field(default_factory=lambda: deque(maxlen=168))
    online: list = field(default_factory=lambda: [1.0]*5)
    totals: list = field(default_factory=lambda: [0.0]*5)
    frozen: int = 0
    periodic: int = 0
    frozen_done: bool = False
    periodic_last: int = -1
    pending: deque = field(default_factory=deque)
    intervals: dict = field(default_factory=lambda: {
        **{name: Interval("normalized") for name in POINTS},
        "online_raw": Interval("raw"), "online_aci": Interval("aci"),
        "online_adaptive": Interval("adaptive"),
    })

    def mature(self, slot, y):
        while self.pending and self.pending[0][0] <= slot:
            target, experts, scale, issued = self.pending.popleft()
            if slot != target:
                raise AssertionError("chronological target maturity required")
            if y is None:
                continue
            errors = [abs(y-x)/scale for x in experts]
            for j, e in enumerate(errors):
                self.online[j] = 0.97*self.online[j]+0.03*min(20.0, e)
                if target < self.freeze_at:
                    self.totals[j] += e
            self.recent.append(errors)
            for name, (point, options) in issued.items():
                self.intervals[name].observe(y, point, scale, options)

    def forecast(self, origin, experts, scale, lower):
        if not self.frozen_done and origin >= self.freeze_at:
            self.frozen = min(range(5), key=lambda j: self.totals[j])
            self.frozen_done = True
        if not self.frozen_done:
            # A prefix-only running selection during warm-up is not scored as
            # the frozen comparison until after the declared freeze boundary.
            self.frozen = min(range(5), key=lambda j: self.totals[j])
        if self.recent and (self.periodic_last < 0 or origin-self.periodic_last >= self.period):
            self.periodic = min(range(5), key=lambda j: sum(v[j] for v in self.recent))
            self.periodic_last = origin
        best = min(self.online)
        weights = [math.exp(-2.0*(v-best)) for v in self.online]
        den = sum(weights)
        online = sum(w*p for w, p in zip(weights, experts, strict=True))/den
        points = {
            "persistence": experts[0], "frozen": experts[self.frozen],
            "periodic": experts[self.periodic], "equal": sum(experts)/len(experts),
            "online": online, "online_raw": online, "online_aci": online,
            "online_adaptive": online,
        }
        issued, result = {}, {}
        for name, point in points.items():
            lo, hi, options = self.intervals[name].issue(point, scale, lower)
            issued[name] = point, options
            result[name] = point, lo, hi
        self.pending.append((origin+self.horizon-1, experts, scale, issued))
        return result


class AdaptiveForecaster:
    """Bounded streaming state; the caller supplies only slots already observed."""
    def __init__(self, *, period=24, freeze_at, lower=0.0):
        if type(period) is not int or not 2 <= period <= 168:
            raise ValueError("period must be a bounded integer")
        if type(freeze_at) is not int or freeze_at < 24:
            raise ValueError("invalid training cutoff")
        if lower is not None and (not math.isfinite(lower) or abs(lower)>1e100):
            raise ValueError("invalid domain lower bound")
        self.period = period
        self.lower = lower
        self.n = 0
        self.values = deque(maxlen=period*7+8)
        self.history = deque(maxlen=24)
        self.last = None
        self.last_slot = None
        self.states = {h:Horizon(h, period, freeze_at) for h in HORIZONS}

    def update(self, y):
        if y is not None and (type(y) not in (float, int) or not -1e100 <= y <= 1e100):
            raise ValueError("invalid observed telemetry")
        slot = self.n
        for state in self.states.values():
            state.mature(slot, y)
        if y is not None:
            if self.last is not None:
                self.history.append(abs(y-self.last)/(slot-self.last_slot))
            self.last, self.last_slot = float(y), slot
        self.values.append(y)
        self.n += 1
        if self.last is None or self.n-self.last_slot > 7:
            return {}
        last = self.last
        scale = max(median(self.history) if self.history else 0.0, abs(last)*0.05, 1e-6)
        def lag(slot_index):
            i = self.n-1-slot_index
            return self.values[-1-i] if 0 <= i < len(self.values) else None
        output = {}
        for h, state in self.states.items():
            target = self.n+h-1
            daily, weekly = lag(target-self.period), lag(target-7*self.period)
            yesterday_now = lag(self.n-1-self.period)
            correction = 0.0 if yesterday_now is None else (last-yesterday_now)/(1.0+h/3.0)
            d = last if daily is None else daily
            w = d if weekly is None else weekly
            adjusted = d if daily is None else d + max(-4*scale, min(4*scale, correction))
            previous = lag(self.n-4)
            trend = 0.0 if previous is None else (last-previous)/3.0
            tr = last + max(-4*scale, min(4*scale, trend*h/(1+h/3)))
            experts = [_clip(v,self.lower) for v in (last,d,w,adjusted,tr)]
            output[h] = state.forecast(self.n, experts, scale, self.lower)
        return output
