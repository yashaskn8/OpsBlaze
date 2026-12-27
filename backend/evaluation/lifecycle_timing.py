"""Fit normal transition timing only on development sessions. Inference uses no labels."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from numbers import Real
from statistics import median

Event = tuple[float, str]


def _gaps(events: Sequence[Event]) -> list[tuple[tuple[str, str], float]]:
    if not 1 <= len(events) <= 16384:
        raise ValueError("empty or oversized lifecycle")
    prior = None
    result = []
    for time, template in events:
        if (
            not isinstance(template, str)
            or not 0 < len(template) <= 1024
            or any(c in template for c in ("\0", "\n", "\r"))
            or not isinstance(time, Real)
            or isinstance(time, bool)
            or not math.isfinite(time)
            or abs(time) > 1e12
        ):
            raise ValueError("invalid event")
        if prior is not None:
            previous, key = prior
            if time < previous:
                raise ValueError("events are not ordered")
            result.append(((key, template), math.log1p(time - previous)))
        prior = time, template
    return result


def _center(values: Sequence[float]) -> tuple[float, float]:
    center = median(values)
    return center, max(0.10, 1.4826 * median(abs(v - center) for v in values))


class LifecycleTimingModel:
    """Robust signed timing surprise per observed transition + total lifecycle.

    Fit-time input and state are explicitly capped. At most one transition
    interval per instance per adjacent event; no cross-instance adjacency.
    This scores completed lifecycles, not forecasts of future VM outcomes.
    """

    def __init__(self) -> None:
        self.scales: dict[tuple[str, str], tuple[float, float]] = {}
        self.span: tuple[float, float] | None = None

    def fit(self, sessions: Sequence[Sequence[Event]]) -> None:
        if not 4 <= len(sessions) <= 10000:
            raise ValueError("normal development sessions required")
        groups: dict[tuple[str, str], list[float]] = defaultdict(list)
        spans = []
        n = 0
        for events in sessions:
            n += len(events)
            if n > 1000000:
                raise ValueError("development fit exceeds event budget")
            for key, value in _gaps(events):
                groups[key].append(value)
            spans.append(math.log1p(events[-1][0] - events[0][0]))
        scales = {
            key: _center(samples)
            for key, samples in groups.items()
            if len(samples) >= 6
        }
        span = _center(spans)
        self.scales, self.span = scales, span

    def scores(self, events: Sequence[Event]) -> tuple[float, float, float]:
        if self.span is None:
            raise ValueError("fit normal development sessions first")
        gaps = _gaps(events)
        z = []
        unseen = 0
        for key, value in gaps:
            fitted = self.scales.get(key)
            if fitted is None:
                unseen += 1
            else:
                z.append(min(30.0, abs(value - fitted[0]) / fitted[1]))
        tail = sorted(z, reverse=True)[:3]
        timing = sum(tail) / max(len(tail), 1)
        span = min(
            30.0,
            abs(math.log1p(events[-1][0] - events[0][0]) - self.span[0]) / self.span[1],
        )
        return timing, span, timing + span + 4.0 * unseen / max(1, len(gaps))
