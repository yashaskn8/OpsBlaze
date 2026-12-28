"""Worst/best-case rates among observed opportunities with unknown outcomes.

No missing-at-random assumption is made. Missing opportunities outside the
observed cohort are not covered; these are deterministic bounds, not CIs.
"""
from typing import Any


def observed_rate_bounds(positive: Any, known: Any, total: Any) -> tuple[float, float] | None:
    if not (type(positive) is int and type(known) is int and type(total) is int
            and 0 <= positive <= known <= total <= 10**12 and total > 0):
        return None
    return positive / total, (positive + total - known) / total
