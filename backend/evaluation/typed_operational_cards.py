"""Read-only telemetry evidence cards for offline diagnosis experiments.

Cards retain a producer's native units and record lineage. A derived feature
is NOT a new measured record, a verified failure, or authority to act.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median

MAX_MAG = 1e100


def canonical(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@dataclass(frozen=True, slots=True)
class MeasuredSample:
    producer: str
    service: str
    descriptor: str
    unit: str
    time_ns: int
    record_ref: str
    value: float


@dataclass(frozen=True, slots=True)
class EvidenceCard:
    producer: str
    service: str
    descriptor: str
    unit: str
    count: int
    first_time_ns: int
    last_time_ns: int
    lineage_sha256: str
    # These are summaries of observed numbers. No failure attribute.
    median: float
    q95: float
    mean: float


def _quantile(values: Sequence[float], p: float) -> float:
    values = sorted(values)
    i = p * (len(values) - 1)
    lo = math.floor(i)
    return values[lo] + (i - lo) * (values[math.ceil(i)] - values[lo])


def extract_cards(samples: Iterable[MeasuredSample], *, window_ns: int) -> tuple[tuple[EvidenceCard, ...], dict[str, int]]:
    """Retain exact records per descriptor, quarantining contradictory identities."""
    if type(window_ns) is not int or window_ns <= 0:
        raise ValueError("invalid evidence window")
    table: dict[tuple[str, str, str], MeasuredSample] = {}
    ambiguous: set[tuple[str, str, str]] = set()
    primary_identity: dict[tuple[str,str], tuple[str,int]] = {}
    primary_conflicts: set[tuple[str,str]] = set()
    stats = dict.fromkeys(("received", "duplicate", "conflict", "invalid", "admitted"), 0)
    for sample in samples:
        stats["received"] += 1
        if (not sample.producer or not sample.service or not sample.descriptor or not sample.unit
                or not sample.record_ref or type(sample.time_ns) is not int or not 0 <= sample.time_ns < window_ns
                or type(sample.value) not in (int, float) or not -MAX_MAG <= sample.value <= MAX_MAG):
            stats["invalid"] += 1
            continue
        # One source observation can expose distinct descriptors (e.g. duration
        # and status) but does not turn into a new independent producer.
        primary = sample.producer, sample.record_ref
        subject = sample.service, sample.time_ns
        if primary_identity.setdefault(primary, subject) != subject:
            primary_conflicts.add(primary)
        key = sample.producer, sample.record_ref, sample.descriptor
        if key in ambiguous:
            stats["conflict"] += 1
            continue
        previous = table.get(key)
        if previous is None:
            table[key] = sample
        elif previous == sample:
            stats["duplicate"] += 1
        else:
            ambiguous.add(key)
            table.pop(key)
            stats["conflict"] += 2
    groups: dict[tuple[str, str, str, str], list[MeasuredSample]] = defaultdict(list)
    kept = [sample for sample in table.values()
            if (sample.producer,sample.record_ref) not in primary_conflicts]
    stats["conflict"] += len(table)-len(kept)
    for sample in kept:
        groups[(sample.producer, sample.service, sample.descriptor, sample.unit)].append(sample)
    result = []
    for (producer, service, descriptor, unit), rows in sorted(groups.items()):
        times = [r.time_ns for r in rows]
        values = [r.value for r in rows]
        digest = hashlib.sha256()
        digest.update(canonical([producer, service, descriptor, unit]))
        for row in sorted(rows, key=lambda r: r.record_ref):
            encoded = canonical([row.record_ref, row.time_ns, row.value])
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        result.append(EvidenceCard(producer, service, descriptor, unit, len(rows),
                                   min(times), max(times), digest.hexdigest(), median(values), _quantile(values, .95),
                                   math.fsum(values)/len(values)))
    stats["admitted"] = len(kept)
    return tuple(result), stats


@dataclass(frozen=True, slots=True)
class DerivedDeparture:
    producer: str
    service: str
    descriptor: str
    unit: str
    score: float
    observed_card_sha256: str
    normal_card_sha256s: tuple[str, ...]


def _safe_distance(value: float, center: float, spread: float) -> float:
    denominator = abs(value) + abs(center)
    if denominator == 0:
        return 0.0
    attenuation = 1.0 + spread / (abs(center) + spread) if spread > 0 else 1.0
    return abs(value - center) / denominator / attenuation


def card_distances(query: Sequence[EvidenceCard], references: Sequence[Sequence[EvidenceCard]]) -> tuple[dict[str, float], tuple[DerivedDeparture, ...]]:
    """Compare like service/descriptor/unit within same-system reference windows.

    Two or more distinct normal windows with the same descriptor are required.
    Missing signals produce no distance and no negative observation.
    """
    by_key: dict[tuple[str, str, str, str], list[EvidenceCard]] = defaultdict(list)
    for window in references:
        distinct = {}
        for card in window:
            key = card.producer, card.service, card.descriptor, card.unit
            if key in distinct and distinct[key] != card:
                raise ValueError("ambiguous evidence card")
            distinct[key] = card
        for key, card in distinct.items():
            by_key[key].append(card)
    derived = []
    for card in query:
        previous = by_key[card.producer, card.service, card.descriptor, card.unit]
        if len(previous) < 2:
            continue
        scores = []
        for key in _stats(card):
            center = median(getattr(other, key) for other in previous)
            spread = median(abs(getattr(other, key)-center) for other in previous)
            scores.append(_safe_distance(getattr(card, key), center, spread))
        derived.append(DerivedDeparture(card.producer, card.service, card.descriptor, card.unit,
                        max(scores), card.lineage_sha256, tuple(sorted(c.lineage_sha256 for c in previous))))
    by_producer: dict[str, list[float]] = defaultdict(list)
    for d in derived:
        by_producer[d.producer].append(d.score)
    # Fixed high quantile; sparse root signals can survive pooled normal KPIs.
    # This is a score, not a probability or a validated threshold.
    return {k: _quantile(v, .90) for k, v in sorted(by_producer.items())}, tuple(derived)


def _stats(card: EvidenceCard) -> tuple[str, ...]:
    # Rare measured status failures should not disappear merely because even
    # the 95th percentile of an indicator series is still zero.
    return ("mean",) if card.unit.startswith("binary_") else ("median", "q95")


def as_families(cards: Sequence[EvidenceCard]) -> Mapping[str, Mapping[str, float]]:
    """Expose exactly the same derived card set for pooled comparator semantics."""
    groups: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for card in cards:
        for name in _stats(card):
            key = card.producer, card.descriptor+"|"+card.unit, name
            groups[key].append(getattr(card, name))
    result: dict[str, dict[str, float]] = defaultdict(dict)
    for (producer, descriptor, fn), values in sorted(groups.items()):
        result[producer][f"{descriptor}:{fn}:cross_service_q50"] = median(values)
        result[producer][f"{descriptor}:{fn}:cross_service_q95"] = _quantile(values, .95)
    return dict(result)
