"""Deterministic bounded service-exposure inference with incomplete relations.

All thresholds, candidate incidence matrices and measurement bands are supplied
and trusted by the caller. An exposure label is not an independently verified
fault, operational incident, or causal harm prediction.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations, product
from math import comb
from operator import index


@dataclass(frozen=True)
class Result:
    status: str
    possible_victims: tuple[int, ...]
    necessary_victims: tuple[int, ...]
    exact_victims: tuple[int, ...] | None
    origin_supports: tuple[tuple[int, ...], ...]
    states_examined: int
    feasible_states: int


def integer(x):
    if isinstance(x, bool):
        raise TypeError("integer units, not Boolean")
    try:
        return index(x)
    except TypeError as e:
        raise ValueError("integer units required") from e


def band(v):
    if v is None:
        return None
    lo, hi = map(integer, v)
    if not -4096 <= lo <= hi <= 4096:
        raise ValueError("invalid bounded measurement band")
    return lo, hi


def solve(
    topologies,
    resource_bands,
    service_bands,
    thresholds,
    *,
    max_strength=3,
    max_faults=2,
    drift_bounds=(0, 2),
    budget=100000,
):
    """Return exact possible/necessary exposure and origin supports.

    Each feasible finite world has an explicitly allowed full incidence matrix,
    integer nonnegative resource strengths with bounded sparse support, and a
    common signed calibration offset. Missing observations impose no constraint.
    The full origin support and source-independent target-set projection are
    independent outputs. Budget exhaustion never produces a partial answer.
    """
    max_strength, max_faults, budget = map(integer, (max_strength, max_faults, budget))
    drift = band(drift_bounds)
    if (
        not 1 <= max_strength <= 32
        or not 0 <= max_faults <= 2
        or not 0 <= budget <= 500000
    ):
        raise ValueError("outside finite profile")
    if drift is None:
        raise ValueError("explicit drift range required")
    rb = tuple(map(band, resource_bands))
    sb = tuple(map(band, service_bands))
    q = tuple(map(integer, thresholds))
    nr = len(rb)
    ns = len(sb)
    if not 1 <= nr <= 32 or not 1 <= ns <= 128 or len(q) != ns:
        raise ValueError("invalid resource/service dimensions")
    if any(not 1 <= v <= 64 for v in q):
        raise ValueError("invalid exposure threshold")
    topo = tuple(tuple(tuple(map(integer, row)) for row in a) for a in topologies)
    if not 1 <= len(topo) <= 32 or any(
        len(a) != ns
        or any(len(row) != nr or any(v not in (0, 1) for v in row) for row in a)
        for a in topo
    ):
        raise ValueError("invalid topology hypotheses")
    # Identical alternative layouts are not additional evidence.
    topo = tuple(dict.fromkeys(topo))
    count = len(topo) * sum(
        comb(nr, k) * max_strength**k for k in range(min(max_faults, nr) + 1)
    )
    if count > budget:
        return Result("incomplete", (), (), None, (), 0, 0)
    may = set()
    must = set(range(ns))
    origins = set()
    num = 0

    def intersect(d, b, physical):
        if b is None:
            return d
        return max(d[0], b[0] - physical), min(d[1], b[1] - physical)

    for k in range(min(max_faults, nr) + 1):
        for origin in combinations(range(nr), k):
            for weights in product(range(1, max_strength + 1), repeat=k):
                strength = dict(zip(origin, weights, strict=True))
                d = drift
                for node, b in enumerate(rb):
                    d = intersect(d, b, strength.get(node, 0))
                    if d[0] > d[1]:
                        break
                if d[0] > d[1]:
                    continue
                for a in topo:
                    physical = tuple(
                        sum(row[j] * w for j, w in strength.items()) for row in a
                    )
                    local = d
                    for b, x in zip(sb, physical, strict=True):
                        local = intersect(local, b, x)
                        if local[0] > local[1]:
                            break
                    if local[0] > local[1]:
                        continue
                    v = {i for i, x in enumerate(physical) if x >= q[i]}
                    num += 1
                    may.update(v)
                    must.intersection_update(v)
                    origins.add(origin)
    if not num:
        return Result("inconsistent", (), (), None, (), count, 0)
    return Result(
        "complete",
        tuple(sorted(may)),
        tuple(sorted(must)),
        tuple(sorted(may)) if may == must else None,
        tuple(sorted(origins)),
        count,
        num,
    )
