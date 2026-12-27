"""Index equal-horizon closed incident windows without relying on telemetry row order."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
import math

Window = tuple[float, float, float]


class IncidentWindowIndex:
    """O(W) retained windows; O(log W + matches) for chronological catalogs.

    Both endpoints are inclusive. A row shared by overlapping incidents is
    delivered to each of them. Distinct catalog entries with identical times
    stay distinct, and matches retain catalog order regardless of source order.
    """

    def __init__(self, windows: Sequence[Window]) -> None:
        if any(not all(math.isfinite(t) for t in w) or not w[0] <= w[1] <= w[2] for w in windows):
            raise ValueError("invalid incident evaluation window")
        entries = tuple(sorted(enumerate(windows), key=lambda item: item[1][0]))
        self._starts = tuple(w[0] for _, w in entries)
        self._ends = tuple(w[2] for _, w in entries)
        if any(a > b for a, b in zip(self._ends, self._ends[1:])):
            raise ValueError("incident window endpoints must be co-monotone")
        self._catalog_order = all(i == j for i, (j, _) in enumerate(entries))
        self._entries = entries

    def matches(self, timestamp: float) -> tuple[tuple[int, Window], ...]:
        if not math.isfinite(timestamp):
            return ()
        lo = bisect_left(self._ends, timestamp)
        hi = bisect_right(self._starts, timestamp)
        matches = self._entries[lo:hi]
        return matches if self._catalog_order or len(matches) < 2 else tuple(sorted(matches))
