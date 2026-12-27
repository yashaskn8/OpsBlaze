"""Conservative experimental RCA tie-break from observed, typed resource limits.

Percent/fraction gauges must declare their units; bytes or counts require a same-entity,
same-sensor denominator. Raw counters, fleet-relative magnitude and component names are
not proof of saturation. A witness is a temporal association, never proof of causality.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median

from backend.evaluation.causal_evidence_contract import (
    resolve_metric_entity,
    validate_metric_input,
)

_PRE_BINS, _POST_BINS = (
    15,
    10,
)  # This candidate is only qualified for the pinned 60s replay.
_RESOURCE = re.compile(
    r"\b(cpu|processor|mem|memory|heap|disk|fs|filesystem|swap|thread|pool|queue|connection|session)\b"
)
_PERCENT = {"pct", "percent", "percentage"}
_FRACTION = {"fraction", "ratio"}
_DENOM = {"total", "limit", "max", "capacity"}
_USED = {"used", "usage", "consumed", "running", "active"}
_FREE = {"free", "available", "idle", "remaining"}


@dataclass(frozen=True)
class Witness:
    entity: str
    family: str
    pre_fraction: float
    post_fraction: float


def _tokens(name: str) -> list[str]:
    # Retain deployment/sensor qualifiers in denominator joins: no cross-sensor joins.
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return re.findall(r"[a-z]+|\d+", split.lower())


def _witness(
    entity: str, kind: str, pre: list[float], post: list[float]
) -> Witness | None:
    if (
        len(pre) != _PRE_BINS
        or len(post) != _POST_BINS
        or any(not 0 <= x <= 1 for x in (*pre, *post))
    ):
        return None
    base = median(pre[-5:])
    high = median(post[:5])
    # Exclude chronic saturation, one-sample spikes, slow pre-existing rise and ambiguous windows.
    if max(pre[-5:]) > 0.75 or median(pre) > 0.70 or high < 0.85 or high - base < 0.25:
        return None
    if sum(x >= 0.80 for x in post[:5]) < 4:
        return None
    return Witness(entity, kind, base, high)


def capacity_witnesses(
    candidates: list[str], series: dict[str, tuple[list[float], list[float]]]
) -> dict[str, Witness]:
    validate_metric_input(candidates, series)
    owners = set(candidates)
    partners = {}
    found: dict[str, Witness] = {}

    def accept(proof: Witness | None) -> None:
        if proof and (
            proof.entity not in found
            or proof.post_fraction - proof.pre_fraction
            > found[proof.entity].post_fraction - found[proof.entity].pre_fraction
        ):
            found[proof.entity] = proof

    for col, (pre, post) in sorted(series.items()):
        entity = resolve_metric_entity(col, owners)
        if not entity or len(pre) != _PRE_BINS or len(post) != _POST_BINS:
            continue
        name = col[len(entity) :].lstrip("_:.")
        # Numeric sensor suffix (e.g. itemid) is not part of the visible metric unit,
        # but is preserved in denominator keys. Distinct IDs must never be spliced.
        terms = _tokens(name)
        tokens = set(terms)
        if not _RESOURCE.search(" ".join(terms)):
            continue
        is_free = bool(tokens & _FREE)
        if tokens & (_PERCENT | _FRACTION):
            if "fragmentation" in tokens or tokens.intersection(
                {"rate", "increase", "growth", "delta", "change", "error"}
            ):
                continue
            # A fraction/ratio of an unrelated resource counter is not utilization.
            if (
                not tokens & (_USED | _FREE | {"util", "utilization", "load"})
                and not tokens & _PERCENT
            ):
                continue
            denom = 100.0 if tokens & _PERCENT else 1.0
            a = [x / denom for x in pre]
            b = [x / denom for x in post]
            if is_free:
                a, b = [1.0 - x for x in a], [1.0 - x for x in b]
            accept(
                _witness(
                    entity,
                    "explicit_fraction" if denom == 1 else "explicit_percent",
                    a,
                    b,
                )
            )
            continue
        roles = [
            r
            for r, g in (("used", _USED), ("free", _FREE), ("capacity", _DENOM))
            if tokens & g
        ]
        if len(roles) != 1:
            continue
        role = roles[0]
        stem = tuple(t for t in terms if t not in _USED | _FREE | _DENOM)
        if not stem:
            continue
        # If a stem/role is ambiguous, reject this join rather than arbitrarily choosing a sensor.
        pool = partners.setdefault((entity, stem), {})
        pool[role] = None if role in pool else (pre, post)
    for (entity, _), pool in partners.items():
        den = pool.get("capacity")
        if den is None or any(v <= 0 for v in (*den[0], *den[1])):
            continue
        # An abruptly lowered quota is a legitimate cause of saturation but needs a separate,
        # independently qualified intervention test; do not treat it as a constant here.
        if max((*den[0], *den[1])) > 1.02 * min((*den[0], *den[1])):
            continue
        for role in ("used", "free"):
            num = pool.get(role)
            if num is None:
                continue
            fraction = [[x / y for x, y in zip(n, d)] for n, d in zip(num, den)]
            if role == "free":
                fraction = [[1.0 - x for x in seq] for seq in fraction]
            accept(_witness(entity, "matched_capacity_ratio", *fraction))
    return found


def apply_capacity_witness(
    incumbent: list[str], evidence: dict[str, Witness]
) -> tuple[list[str], Witness | None]:
    if len(evidence) != 1:
        return list(incumbent), None
    entity, proof = next(iter(evidence.items()))
    if entity not in incumbent or proof.entity != entity:
        raise ValueError("capacity witness outside candidate cohort")
    return [entity, *(x for x in incumbent if x != entity)], proof
