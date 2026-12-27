"""Bounded, non-authorizing retrospective review queues. One instance per estate.

Inputs are one *completed* clock hour of ordinal, label-free prior-evidence
ranks. Nothing is a probability of compromise or an online authentication
decision. Tied groups that exceed remaining capacity cause abstention, not
arbitrary selection by user identity, timestamp, or row number.
"""

from __future__ import annotations

from collections import deque

import numpy as np

_MAX_ROWS = 100_000
_BINS = 641  # 64 bins/unit over validated scores [0, 10]


def _top_groups(values: np.ndarray, budget: int) -> np.ndarray:
    eligible = values > 0
    if not budget or not np.any(eligible):
        return np.zeros(len(values), dtype=bool)
    distinct, counts = np.unique(values[eligible], return_counts=True)
    fit = counts[::-1].cumsum() <= budget
    if not np.any(fit):
        return np.zeros(len(values), dtype=bool)
    return eligible & (values >= distinct[-int(fit.sum())])


class ClosedHourReview:
    """Compare warm-only ranking to coverage-aware prior stratum percentiles.

    Each queue uses at most floor(all attempts/1000) referrals per closed
    hour. Prior calibration stores only two bounded histograms for each of
    the preceding 24 hours. Warm scores take precedence for eligible users;
    the cold prior never becomes a second independent vote. Scores of zero,
    absent evidence, and strata without sufficient past support abstain.
    """

    def __init__(self):
        self._history = deque()
        self._total = np.zeros((2, _BINS), dtype=np.int64)
        self._last_hour: int | None = None

    def decide(
        self,
        hour: int,
        warm: np.ndarray,
        cold: np.ndarray,
        *,
        complete: bool,
        include_partial_archive_edges: bool = False,
    ):
        """Declare the source coverage, never infer a complete hour from its events.

        The default treatment of an incomplete boundary is abstention without
        learning from that hour. Only the explicitly selected historical
        partition comparator scores and learns from partial edge buckets.
        """
        if (
            type(complete) is not bool
            or type(include_partial_archive_edges) is not bool
        ):
            raise ValueError("explicit source coverage required")
        if (
            type(hour) is not int
            or not 0 <= hour <= 2**31
            or (self._last_hour is not None and hour <= self._last_hour)
        ):
            raise ValueError("completed hours must increase")
        if (
            not isinstance(warm, np.ndarray)
            or not isinstance(cold, np.ndarray)
            or warm.ndim != 1
            or warm.shape != cold.shape
            or not 1 <= warm.size <= _MAX_ROWS
        ):
            raise ValueError("two aligned bounded score vectors required")
        for vector in (warm, cold):
            if (
                vector.dtype.kind != "f"
                or not np.isfinite(vector).all()
                or np.any(((vector < 0) & (vector != -1)) | (vector > 10))
            ):
                raise ValueError("invalid or non-finite evidence rank")
        while self._history and self._history[0][0] < hour - 24:
            _, expired = self._history.popleft()
            self._total -= expired
        if not complete and not include_partial_archive_edges:
            self._last_hour = hour
            return np.zeros(warm.size, dtype=bool), np.zeros(warm.size, dtype=bool)
        budget = warm.size // 1000
        priority = np.zeros(warm.size, dtype=float)
        hist = np.zeros_like(self._total)
        for side, (mask, values) in enumerate(
            ((warm >= 0, warm), ((warm < 0) & (cold >= 0), cold))
        ):
            scores = values[mask]
            bins = (scores * 64).astype(int)
            hist[side] = np.bincount(bins, minlength=_BINS)
            n = self._total[side].sum()
            if n < 100:
                continue
            upper = self._total[side][::-1].cumsum()[::-1]
            # Negative log-tail monotonic transform unnecessary: 1 minus
            # smoothed inclusive-tail probability puts the strata on one scale.
            priority[mask] = np.where(scores > 0, 1 - (1 + upper[bins]) / (1 + n), 0)
        self._total += hist
        self._history.append((hour, hist))
        self._last_hour = hour
        return _top_groups(warm, budget), _top_groups(priority, budget)
