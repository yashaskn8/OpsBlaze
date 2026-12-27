"""Small, bounded, prequential score for regularly sampled scalar telemetry.

No model fitting at inference, labels, series identity or external service. Each
forecast and scale is formed before the current observation is ingested.
"""

from __future__ import annotations

import math
from collections import deque
from numbers import Real


class CausalResidualDetector:
    """Competing level, last-observation and seasonal forecasts with robust updates.

    A slower bias accumulator retains evidence for a sustained shift. Two
    separately exposed score families allow validation against simple baselines.
    A missing/nonfinite observation is rejected without changing state. Reset
    the instance across asset boundaries and large sampling discontinuities.
    """

    def __init__(self, *, season_steps: int = 288, warmup: int = 48) -> None:
        if type(season_steps) is not int or not 2 <= season_steps <= 4096:
            raise ValueError("season_steps must be an integer in [2, 4096]")
        if type(warmup) is not int or not 4 <= warmup <= 4096:
            raise ValueError("warmup must be an integer in [4, 4096]")
        self.warmup = warmup
        self.history: deque[float] = deque(maxlen=season_steps)
        self.count = 0
        self.level = self.last = self.bias = self.persistence = 0.0
        self.errors = [0.0, 0.0, 0.0]
        self.counts = [0, 0, 0]

    def observe(self, value: float) -> tuple[float, float]:
        if not isinstance(value, Real) or isinstance(value, bool):
            raise TypeError("numeric telemetry required")
        try:
            x = float(value)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("numeric telemetry required") from exc
        if not math.isfinite(x) or abs(x) > 1e100:
            raise ValueError("value must be finite with magnitude <= 1e100")
        if self.count == 0:
            self.level = self.last = x
        forecasts = [self.level, self.last]
        if len(self.history) == self.history.maxlen:
            forecasts.append(self.history[0])
        floor = max(1e-9, abs(self.level) * 0.001)
        # Select using past absolute forecast error ONLY. Seasonal expert
        # earns eligibility after its own warm-up, never on its current error.
        eligible = [k for k in range(len(forecasts)) if self.counts[k] >= self.warmup]
        k = min(eligible, key=lambda i: self.errors[i]) if eligible else 0
        z = (x - forecasts[k]) / max(floor, self.errors[k])
        z = max(-25.0, min(25.0, z))
        self.bias = 0.9 * self.bias + 0.1 * z
        impulse = abs(z)
        signed_level = (x - self.level) / max(floor, self.errors[0])
        persistent = max(min(25.0, abs(signed_level)), 2.5 * abs(self.bias), impulse)
        self.persistence = max(0.96 * self.persistence, persistent)
        if self.count < self.warmup:
            self.persistence = 0.0
        for i, forecast in enumerate(forecasts):
            loss = abs(x - forecast)
            n = self.counts[i]
            if n >= self.warmup:
                loss = min(loss, 8 * max(floor, self.errors[i]))
            rate = max(1 / 64, 1 / (n + 1))
            self.errors[i] += rate * (loss - self.errors[i])
            self.counts[i] += 1
        step = x - self.level
        if self.count >= self.warmup:
            bound = 8 * max(floor, self.errors[0])
            step = max(-bound, min(bound, step))
        self.level += 0.065 * step
        self.history.append(x)
        self.last = x
        self.count += 1
        return (impulse if eligible else 0.0, self.persistence)
