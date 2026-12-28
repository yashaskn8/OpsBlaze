"""Offline operational incident scoring from measured, producer-scoped evidence.

This is not a compromise detector. Families, rather than upstream role votes,
are the unit of aggregation. Replayed citations cannot multiply support.
No observation family is statistically independent merely because its name differs.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median


@dataclass(frozen=True, slots=True)
class Window:
    system: str
    # A family refers to the original producer modality. Within each family,
    # features are bounded summaries; duplicate role-level views aren't inputs.
    families: Mapping[str, Mapping[str, float]]


def _finite(values: Iterable[float]) -> list[float]:
    return [float(value) for value in values if math.isfinite(value)]


def _quantile(values: Iterable[float], p: float) -> float | None:
    values = sorted(_finite(values))
    if not values:
        return None
    pos = p * (len(values) - 1)
    lower = math.floor(pos)
    return values[lower] + (pos - lower) * (values[math.ceil(pos)] - values[lower])


def family_distances(row: Window, normals: Sequence[Window]) -> dict[str, float]:
    """A bounded departure score, not a calibrated probability of failure.

    Prefer same-system healthy reference windows. Never estimate a scale from
    the queried window. Missing modalities and unsupported descriptors abstain.
    """
    out = {}
    for family, observed in row.families.items():
        scores = []
        for key, value in observed.items():
            if not math.isfinite(value):
                continue
            previous = _finite(
                item.families[family][key]
                for item in normals
                if item.system == row.system and key in item.families.get(family, {})
            )
            if not previous:
                continue
            center = median(previous)
            # Symmetric unitless departure (bounded when normal values are
            # zero) downweighted for natural variation among normal windows.
            magnitude = abs(center) + abs(value)
            departure = abs(value - center) / magnitude if magnitude else 0.0
            spread = median(abs(p - center) for p in previous)
            attenuation = 1.0 + (spread / (abs(center) + spread) if spread else 0.0)
            scores.append(departure / attenuation)
        if scores:
            out[family] = float(_quantile(scores, 0.75))
    return out


def fit_reliability(
    pairs: Sequence[tuple[Mapping[str, float], Mapping[str, float]]],
) -> dict[str, float]:
    """Shrink observed paired ranking reliability toward 1/2; DEV pairs only."""
    support: dict[str, list[float]] = defaultdict(list)
    for normal, incident in pairs:
        for family in normal.keys() & incident.keys():
            a, b = normal[family], incident[family]
            if math.isfinite(a) and math.isfinite(b):
                support[family].append(1.0 if b > a else 0.0 if b < a else 0.5)
    return {k: (1.0 + sum(v)) / (2.0 + len(v)) for k, v in sorted(support.items())}


def fuse(scores: Mapping[str, float], reliability: Mapping[str, float]) -> dict[str, float | None]:
    usable = {k: s for k, s in scores.items() if math.isfinite(s)}
    if not usable:
        return {"strongest": None, "mean": None, "majority": None, "reliable": None}
    weights = {k: reliability.get(k, 0.5) for k in usable}
    if any(not math.isfinite(w) or not 0.0 <= w <= 1.0 for w in weights.values()):
        raise ValueError("invalid reliability")
    total = sum(weights.values())
    return {
        "strongest": max(usable.values()),
        "mean": sum(usable.values()) / len(usable),
        # Order statistic: a strict majority must exceed the downstream cutoff.
        "majority": sorted(usable.values(), reverse=True)[len(usable) // 2],
        "reliable": sum(weights[k] * s for k, s in usable.items()) / total if total else None,
    }
