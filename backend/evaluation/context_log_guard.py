"""Offline selective corrections from dated evidence, not proof of compromise."""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from numbers import Integral, Real

import numpy as np

_MAX_KEYS = 131_072
_MAX_PER_WINDOW = 65_536
_MAX_PAIRS = 4_000_000
_MAX_COUNT = 2**53 - 1


def _integer(value: object, lo: int, hi: int) -> bool:
    return (isinstance(value, Integral) and not isinstance(value, (bool, np.bool_))
            and lo <= value <= hi)


def _key(text: object) -> str:
    if not isinstance(text, str) or not 1 <= len(text) <= 8192:
        raise ValueError("expected bounded nonempty template")
    return text


@dataclass(frozen=True, slots=True)
class Certificate:
    positive_support: float
    normal_support: float
    distinct_historical_days: int

    def __post_init__(self):
        if not _integer(self.distinct_historical_days, 0, _MAX_PAIRS):
            raise ValueError("invalid historic day count")
        if any(not isinstance(x, Real) or isinstance(x, (bool, np.bool_))
               or not 0 <= x <= 1 for x in (self.positive_support, self.normal_support)):
            raise ValueError("invalid finite support")


def lower_wilson(successes: int, observations: int) -> float:
    """Support statistic only: dependent log lines are not independent trials."""
    if not _integer(observations, 0, _MAX_COUNT) or not _integer(successes, 0, observations):
        raise ValueError("invalid bounded binomial counts")
    if observations == 0:
        return 0.0
    z = 1.96
    p = successes / observations
    correction = z * z / observations
    return max(0.0, (
        p + correction / 2 - z * math.sqrt((p * (1 - p) + correction / 4) / observations)
    ) / (1 + correction))


def fit_context_certificates(root_counts, development_windows) -> dict[str, Certificate]:
    """Cap fitting state; repeated observations of a template on one day count once."""
    counts: dict[str, list[int]] = {}
    days: dict[str, set[int]] = defaultdict(set)
    for i, (text, label, frequency) in enumerate(root_counts):
        text = _key(text)
        if (i >= _MAX_PAIRS or not (isinstance(label, (bool, np.bool_)) or _integer(label, 0, 1))
                or not _integer(frequency, 1, _MAX_COUNT)):
            raise ValueError("bounded binary counts required")
        if text not in counts and len(counts) >= _MAX_KEYS:
            raise ValueError("too many training templates")
        slot = counts.setdefault(text, [0, 0])
        slot[int(label)] += int(frequency)
        if sum(slot) > _MAX_COUNT:
            raise ValueError("aggregate count exceeds precision limit")
    pairs = 0
    for i, row in enumerate(development_windows):
        if i >= _MAX_PAIRS or not _integer(row["id"], 0, _MAX_COUNT):
            raise ValueError("invalid five-minute bucket")
        day = int(row["id"]) // 288
        for j, (text, freq) in enumerate(row["templates"]):
            text = _key(text)
            pairs += 1
            if j >= _MAX_PER_WINDOW or pairs > _MAX_PAIRS or not _integer(freq, 1, _MAX_COUNT):
                raise ValueError("invalid or oversized template history")
            if text in counts:
                days[text].add(day)
    return {
        text: Certificate(lower_wilson(pos, neg + pos), lower_wilson(neg, neg + pos),
                          len(days[text]))
        for text, (neg, pos) in counts.items()
    }


def guarded_decision(
    base: bool, texts: Iterable[str], table: Mapping[str, Certificate], *,
    days: int, margin: float, allow_clear: bool,
) -> bool:
    """One pass, constant auxiliary memory; unknown context cannot clear a page."""
    if not isinstance(base, (bool, np.bool_)) or not isinstance(allow_clear, (bool, np.bool_)):
        raise ValueError("explicit boolean incumbent and clear permission required")
    if (not _integer(days, 1, _MAX_PAIRS) or not isinstance(margin, Real)
            or isinstance(margin, (bool, np.bool_)) or not 0 < margin <= 1):
        raise ValueError("invalid certificate operating policy")
    seen = rescue = False
    clear = True
    for i, text in enumerate(texts):
        if i >= _MAX_PER_WINDOW:
            raise ValueError("too many templates in a window")
        evidence = table.get(_key(text))
        seen = True
        if evidence is None:
            clear = False
        elif not isinstance(evidence, Certificate):
            raise ValueError("unexpected certificate type")
        elif evidence.distinct_historical_days < days:
            clear = False
        else:
            rescue |= evidence.positive_support >= margin
            clear &= evidence.normal_support >= margin
    return bool(rescue or (base and not (seen and allow_clear and clear)))
