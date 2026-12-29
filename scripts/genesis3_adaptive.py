"""Offline evaluation of online quantile combination with delayed feedback.

Learn separate center and tail weights. Use discounted, bounded linearized
pinball regrets in a variant of ML-Poly (Gaillard et al., PMLR 35, 2014).
Quantile-specific aggregation and forgetting follow the motivation of
Berrisch & Ziel (IJF 2024, doi:10.1016/j.ijforecast.2024.01.005). This
heuristic targets 90% intervals without a coverage or regret guarantee.
"""

from collections import deque
from statistics import median

from backend.evaluation.genesis_adaptive_forecast import HORIZONS, _clip
from scripts.genesis3_direct import Forecaster as Direct
from scripts.genesis3_forecast import Forecaster as Analogue

METHODS = ("adaptive",)
_DECAY = 0.5 ** (1 / 168)


class _Pool:
    def __init__(self, quantile, count):
        self.quantile = quantile
        self.regret = [0.0] * count
        self.variance = [0.0] * count

    def predict(self, experts):
        weights = [
            max(0.0, r) / (1 + v)
            for r, v in zip(self.regret, self.variance, strict=True)
        ]
        total = sum(weights)
        if not total:
            return sum(experts) / len(experts)
        value = sum(w * x for w, x in zip(weights, experts, strict=True)) / total
        return max(min(experts), min(max(experts), value))

    def learn(self, experts, prediction, actual, scale):
        gradient = (
            (prediction > actual) - self.quantile if prediction != actual else 0.0
        )
        for i, x in enumerate(experts):
            gain = gradient * max(-4.0, min(4.0, (prediction - x) / scale))
            self.regret[i] = _DECAY * self.regret[i] + gain
            self.variance[i] = _DECAY * self.variance[i] + gain * gain


class _Horizon:
    def __init__(self, period):
        self.center = _Pool(0.5, 4)
        self.low = _Pool(0.05, 3)
        self.high = _Pool(0.95, 3)
        self.pending = {}
        self.scores = deque(maxlen=336)
        self.recent = 0.0
        self.phase = [0.0] * period

    def mature(self, slot, actual):
        issued = self.pending.pop(slot, None)
        if issued is None or actual is None:
            return
        points, point, scale, tails = issued
        self.center.learn(points, point, actual, scale)
        if tails is not None:
            lows, lo, highs, hi = tails
            self.low.learn(lows, lo, actual, scale)
            self.high.learn(highs, hi, actual, scale)
        self.scores.append((actual - point) / scale)
        i = slot % len(self.phase)
        error = abs(actual - point)
        self.recent += 0.05 * (error - self.recent)
        self.phase[i] += 0.1 * (error - self.phase[i])

    def issue(self, target, direct, analogue, last, weekly, lower):
        center = median((direct[0], analogue[0], weekly, last))
        phase = self.phase[target % len(self.phase)]
        scale = max(1e-12, abs(center) * 0.01, (self.recent + phase) / 2)
        # Winsorize individual points around the cross-expert median.
        points = tuple(
            max(center - 6 * scale, min(center + 6 * scale, x))
            for x in (direct[0], analogue[0], weekly, last)
        )
        point = _clip(self.center.predict(points), lower)
        lo = hi = tails = None
        if len(self.scores) >= 24:
            # Signed errors permit asymmetric tails. Each candidate endpoint
            # is projected onto its side of the median before aggregation.
            scores = sorted(self.scores)
            k = max(0, (len(scores) + 1) // 20 - 1)
            # A score issued during a zero run can be enormous once rescaled.
            # Bound tail influence using both current error scale and the
            # analogue's raw, unnormalized residual band.
            limit = max(8 * scale, 2 * (analogue[2] - analogue[1]))
            lows = tuple(
                min(point, max(point - limit, _clip(x, lower)))
                for x in (direct[1], analogue[1], point + scale * scores[k])
            )
            highs = tuple(
                max(point, min(point + limit, x))
                for x in (direct[2], analogue[2], point + scale * scores[-1 - k])
            )
            lo = min(point, _clip(self.low.predict(lows), lower))
            hi = max(point, self.high.predict(highs))
            tails = lows, lo, highs, hi
        self.pending[target] = points, point, scale, tails
        return {"adaptive": (point, lo, hi)}


class Forecaster:
    """One hourly value or None per call. Bounds require 24 matured observations."""

    def __init__(self, *, period=24, lower=0.0):
        self.direct = Direct(period=period, lower=lower)
        self.analogue = Analogue(period=period, lower=lower)
        self.states = {h: _Horizon(period) for h in HORIZONS}
        self.week = 7 * period
        self.history = deque(maxlen=3 * self.week + 3)
        self.lower = lower
        self.last = None
        self.n = 0

    def _weekly(self, h):
        # Shift each prior week's continuation by the median paired level
        # difference at the origin. Damp this shift for longer horizons.
        estimates = []
        for gap in (self.week, 2 * self.week, 3 * self.week):
            if len(self.history) < gap + 3:
                break
            old_target = self.history[-1 - gap + h]
            if old_target is None:
                continue
            shifts = [
                now - past
                for i in range(3)
                if (now := self.history[-1 - i]) is not None
                and (past := self.history[-1 - i - gap]) is not None
            ]
            shift = median(shifts) if shifts else 0.0
            estimates.append(old_target + shift / (1 + h / 6))
        return _clip(median(estimates) if estimates else self.last, self.lower)

    def update(self, actual):
        # The frozen experts validate before mutation and share the same
        # abstention rule. Mature previously issued forecasts even on gaps.
        direct = self.direct.update(actual)
        analogue = self.analogue.update(actual)
        slot = self.n
        self.n += 1
        self.history.append(actual)
        if actual is not None:
            self.last = _clip(actual, self.lower)
        for state in self.states.values():
            state.mature(slot, actual)
        if not direct:
            return {}
        return {
            h: state.issue(
                slot + h,
                direct[h]["direct"],
                analogue[h]["analogue"],
                self.last,
                self._weekly(h),
                self.lower,
            )
            for h, state in self.states.items()
        }
