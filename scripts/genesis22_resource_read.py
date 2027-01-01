"""Bounded exact next-read planning for declared resource relations.

All read outcomes are mathematical predictions in the caller-specified finite
domain. Choosing a hypothetical read does not collect or authorize telemetry.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations, product
from math import comb
from operator import index


@dataclass(frozen=True)
class World:
    exposure: tuple[int, ...]
    origin: tuple[int, ...]
    resource_values: tuple[int, ...]
    service_values: tuple[int, ...]


def integer(v):
    if isinstance(v, bool):
        raise TypeError("integer ticks required")
    return index(v)


def worlds(
    topologies,
    resource_bands,
    service_bands,
    thresholds,
    *,
    max_strength=3,
    max_faults=2,
    drift_bounds=(0, 2),
    budget=200000,
):
    """Complete explicit world enumeration, or None if budget is exceeded."""
    rb, sb = tuple(resource_bands), tuple(service_bands)
    nr, ns = len(rb), len(sb)
    max_strength, max_faults, budget = map(integer, (max_strength, max_faults, budget))
    if (
        not 1 <= nr <= 16
        or not 1 <= ns <= 64
        or not 1 <= max_strength <= 8
        or not 0 <= max_faults <= 2
        or not 0 <= budget <= 200000
    ):
        raise ValueError("bounded read-plan domain exceeded")
    topo = tuple(
        dict.fromkeys(
            tuple(tuple(map(integer, row)) for row in mat) for mat in topologies
        )
    )
    if not 1 <= len(topo) <= 8 or any(
        len(m) != ns or any(len(r) != nr or any(v not in (0, 1) for v in r) for r in m)
        for m in topo
    ):
        raise ValueError("invalid topology alternatives")
    threshold = tuple(map(integer, thresholds))
    dlo, dhi = map(integer, drift_bounds)
    if (
        len(threshold) != ns
        or any(not 1 <= t <= 16 for t in threshold)
        or not -16 <= dlo <= dhi <= 16
    ):
        raise ValueError("invalid threshold or drift")

    def check(b):
        if b is None:
            return None
        lo, hi = map(integer, b)
        if not -128 <= lo <= hi <= 128:
            raise ValueError("invalid observation band")
        return lo, hi

    rb = tuple(map(check, rb))
    sb = tuple(map(check, sb))
    count = (
        len(topo)
        * (dhi - dlo + 1)
        * sum(comb(nr, k) * max_strength**k for k in range(min(max_faults, nr) + 1))
    )
    if count > budget:
        return None
    out = set()

    def observed(vals, bands):
        return all(
            b is None or b[0] <= v <= b[1] for v, b in zip(vals, bands, strict=True)
        )

    for k in range(min(max_faults, nr) + 1):
        for o in combinations(range(nr), k):
            for strengths in product(range(1, max_strength + 1), repeat=k):
                x = dict(zip(o, strengths, strict=True))
                for d in range(dlo, dhi + 1):
                    u = tuple(x.get(j, 0) + d for j in range(nr))
                    if not observed(u, rb):
                        continue
                    for m in topo:
                        physical = tuple(
                            sum(row[j] * w for j, w in x.items()) for row in m
                        )
                        v = tuple(a + d for a in physical)
                        if not observed(v, sb):
                            continue
                        e = tuple(
                            i for i, a in enumerate(physical) if a >= threshold[i]
                        )
                        out.add(World(e, o, u, v))
    # Same measurement and decision world need not be counted multiple times.
    return tuple(
        sorted(
            out,
            key=lambda w: (w.exposure, w.origin, w.resource_values, w.service_values),
        )
    )


def read_partition(feasible, read):
    kind, i = read
    if kind not in ("resource", "service"):
        raise ValueError("invalid measurement kind")
    i = integer(i)
    out = {}
    for world in feasible:
        a = world.resource_values if kind == "resource" else world.service_values
        if not 0 <= i < len(a):
            raise ValueError("invalid read index")
        out.setdefault(a[i], []).append(world)
    return out


def summary(feasible):
    if feasible is None:
        return {
            "status": "incomplete",
            "exposure_sets": None,
            "origin_sets": None,
            "exact_exposure": None,
            "exact_origin": None,
        }
    if not feasible:
        return {
            "status": "inconsistent",
            "exposure_sets": 0,
            "origin_sets": 0,
            "exact_exposure": None,
            "exact_origin": None,
        }
    a = {w.exposure for w in feasible}
    b = {w.origin for w in feasible}
    return {
        "status": "complete",
        "exposure_sets": len(a),
        "origin_sets": len(b),
        "exact_exposure": next(iter(a)) if len(a) == 1 else None,
        "exact_origin": next(iter(b)) if len(b) == 1 else None,
    }


def plan(feasible, menu, *, max_cost=1):
    """Minimax distinct explanation sets, not fitted likelihood.

    Menu is (kind,index,cost) of independently available exact reads. Cost and
    read uniqueness are checked. Strong baseline maximizes output cardinality.
    """
    max_cost = integer(max_cost)
    if not 1 <= max_cost <= 16 or len(menu) > 128:
        raise ValueError("bounded menu required")
    before = summary(feasible)
    if before["status"] != "complete":
        return {"before": before, "recommended": None, "width_baseline": None}
    options = []
    seen = set()
    for kind, i, cost in menu:
        i, cost = integer(i), integer(cost)
        read = (kind, i)
        if read in seen or not 1 <= cost <= 16:
            raise ValueError("invalid menu")
        seen.add(read)
        if cost > max_cost:
            continue
        part = read_partition(feasible, read)
        outcomes = [summary(v) for v in part.values()]
        # No outcome probabilities assumed: only worst-case objective and exact
        # total ambiguity over equally enumerated outcome values for tie-break.
        worst = (
            max(a["exposure_sets"] for a in outcomes),
            max(a["origin_sets"] for a in outcomes),
        )
        total = sum(a["exposure_sets"] + a["origin_sets"] for a in outcomes)
        options.append((worst, total, cost, read, len(part)))
    if not options:
        return {"before": before, "recommended": None, "width_baseline": None}
    best = min(options, key=lambda a: (a[0], a[1] / a[4], a[2], a[3]))
    width = max(options, key=lambda a: (a[4], -a[2], a[3]))
    return {
        "before": before,
        "recommended": best[3],
        "width_baseline": width[3],
        "worst_exposure": best[0][0],
        "worst_origins": best[0][1],
        "baseline_worst_exposure": width[0][0],
        "baseline_worst_origins": width[0][1],
    }


def revise(feasible, read, value):
    """An independently verified exact outcome; impossible outcome inconsistent."""
    if feasible is None:
        return summary(None)
    p = read_partition(feasible, read)
    return summary(p.get(integer(value), ()))
