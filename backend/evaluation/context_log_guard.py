"""Offline, selective correction of window-model predictions using repeated day-level evidence."""

from collections import defaultdict
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Certificate:
    positive_support: float
    normal_support: float
    distinct_historical_days: int


def lower_wilson(successes: int, observations: int) -> float:
    """Conservative support score (not a calibrated confidence interval for dependent log lines)."""
    if observations == 0:
        return 0.0
    z = 1.96
    p = successes / observations
    correction = z * z / observations
    return (
        p
        + correction / 2
        - z * math.sqrt((p * (1 - p) + correction / 4) / observations)
    ) / (1 + correction)


def fit_context_certificates(root_counts, development_windows):
    """Training-only. Evidence repeated within one day cannot create extra day support."""
    counts = defaultdict(lambda: [0, 0])
    days = defaultdict(set)
    for text, label, frequency in root_counts:
        if label not in (0, 1) or not isinstance(frequency, int) or frequency < 1:
            raise ValueError(
                "positive frequency and binary development labels required"
            )
        counts[text][label] += frequency
    for row in development_windows:
        for text, _ in row["templates"]:
            days[text].add(row["id"] // 288)
    return {
        text: Certificate(
            lower_wilson(positive, normal + positive),
            lower_wilson(normal, normal + positive),
            len(days[text]),
        )
        for text, (normal, positive) in counts.items()
    }


def guarded_decision(base, texts, table, *, days, margin, allow_clear):
    """Rescue if a supported anomalous observation is present. Clear only all-supported normal context."""
    observed = [table.get(text) for text in texts]
    if not observed:
        return bool(base)
    eligible = [
        e for e in observed if e is not None and e.distinct_historical_days >= days
    ]
    if any(e.positive_support >= margin for e in eligible):
        return True
    if (
        allow_clear
        and len(eligible) == len(observed)
        and all(e.normal_support >= margin for e in eligible)
    ):
        return False
    return bool(base)
