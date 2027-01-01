"""Bounded relational exposure under shared demand and possible spillover.

Only independently supplied finite topology alternatives, typed observation
bands, and directed transport bounds enter this offline assurance model.
All outputs are conditional on the declared model, not causal detection.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import combinations, product
from math import comb
from operator import index


@dataclass(frozen=True)
class World:
    exposure: tuple[int, ...]
    origin: tuple[int, ...]
    resource_values: tuple[int, ...]
    node_values: tuple[int, ...]
    service_intervals: tuple[tuple[int, int], ...]


def integer(x):
    if isinstance(x, bool):
        raise TypeError("integer units required")
    return index(x)


def band(b):
    if b is None:
        return None
    lo, hi = map(integer, b)
    if not -128 <= lo <= hi <= 128:
        raise ValueError("invalid measured band")
    return lo, hi


def worlds(
    topologies,
    edges,
    node_bands,
    service_bands,
    resource_bands,
    thresholds,
    *,
    max_strength=3,
    max_faults=2,
    node_drift=(0, 2),
    service_drift=(0, 2),
    drift_difference=None,
    spill_denominator=2,
    budget=200000,
):
    """All feasible sparse worlds, None if declared exploration bound is exceeded.

    node_j = x_j+d; service_i = (A*x)_i+e+spill_i; 0<=spill_i<=
    floor(sum_{(u,i)} coefficient[u,i]*(A*x)_u / spill_denominator).
    Optional resource readings bind x and optional drift difference bounds bind
    e-d independently. Spill variables are independent conditional intervals,
    never transitive forced effects. Direct exposure excludes nuisance/spill.
    """
    nb, sb, rb = (
        tuple(map(band, node_bands)),
        tuple(map(band, service_bands)),
        tuple(map(band, resource_bands)),
    )
    nr, ns = len(nb), len(sb)
    max_strength, max_faults, spill_denominator, budget = map(
        integer, (max_strength, max_faults, spill_denominator, budget)
    )
    if (
        not 1 <= nr <= 16
        or len(rb) != nr
        or not 1 <= ns <= 64
        or not 1 <= max_strength <= 5
        or not 0 <= max_faults <= 2
        or not 1 <= spill_denominator <= 16
        or not 0 <= budget <= 200000
    ):
        raise ValueError("world domain exceeded")
    t = tuple(
        dict.fromkeys(
            tuple(tuple(map(integer, row)) for row in mat) for mat in topologies
        )
    )
    if not 1 <= len(t) <= 8 or any(
        len(m) != ns
        or any(len(row) != nr or any(x not in (0, 1) for x in row) for row in m)
        for m in t
    ):
        raise ValueError("invalid topology alternatives")
    q = tuple(map(integer, thresholds))
    if len(q) != ns or any(not 1 <= a <= 16 for a in q):
        raise ValueError("invalid exposure threshold")
    d0, d1 = map(integer, node_drift)
    e0, e1 = map(integer, service_drift)
    coupled = band(drift_difference)
    if not -8 <= d0 <= d1 <= 8 or not -8 <= e0 <= e1 <= 8:
        raise ValueError("invalid shared-demand bounds")
    g = [[] for _ in range(ns)]
    seen = set()
    for u, v, c in edges:
        u, v, c = map(integer, (u, v, c))
        if (
            not 0 <= u < ns
            or not 0 <= v < ns
            or u == v
            or not 0 <= c <= 4
            or (u, v) in seen
        ):
            raise ValueError("invalid verified transport edge")
        seen.add((u, v))
        g[v].append((u, c))
    count = (
        len(t)
        * (d1 - d0 + 1)
        * (e1 - e0 + 1)
        * sum(comb(nr, k) * max_strength**k for k in range(min(nr, max_faults) + 1))
    )
    if count > budget:
        return None

    def observed(values, bands):
        return all(
            b is None or b[0] <= x <= b[1] for x, b in zip(values, bands, strict=True)
        )

    result = set()
    for k in range(min(nr, max_faults) + 1):
        for origin in combinations(range(nr), k):
            for weights in product(range(1, max_strength + 1), repeat=k):
                w = dict(zip(origin, weights, strict=True))
                x = tuple(w.get(j, 0) for j in range(nr))
                if not observed(x, rb):
                    continue
                for d in range(d0, d1 + 1):
                    node = tuple(v + d for v in x)
                    if not observed(node, nb):
                        continue
                    for mat in t:
                        direct = tuple(
                            sum(row[j] * a for j, a in w.items()) for row in mat
                        )
                        caps = tuple(
                            sum(c * direct[u] for u, c in group) // spill_denominator
                            for group in g
                        )
                        exposure = tuple(i for i, v in enumerate(direct) if v >= q[i])
                        for e in range(e0, e1 + 1):
                            if (
                                coupled is not None
                                and not coupled[0] <= e - d <= coupled[1]
                            ):
                                continue
                            intervals = []
                            for physical, cap, obs in zip(
                                direct, caps, sb, strict=True
                            ):
                                lo, hi = physical + e, physical + e + cap
                                if obs is not None:
                                    lo = max(lo, obs[0])
                                    hi = min(hi, obs[1])
                                if lo > hi:
                                    break
                                intervals.append((lo, hi))
                            if len(intervals) == ns:
                                result.add(
                                    World(exposure, origin, x, node, tuple(intervals))
                                )
    return tuple(
        sorted(
            result,
            key=lambda a: (
                a.exposure,
                a.origin,
                a.resource_values,
                a.node_values,
                a.service_intervals,
            ),
        )
    )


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
        "possible_exposure": tuple(sorted(set.union(*map(set, a)))),
        "necessary_exposure": tuple(sorted(set.intersection(*map(set, a)))),
    }


def interval(w, read):
    kind, i = read
    i = integer(i)
    if kind == "resource":
        a = w.resource_values
    elif kind == "node":
        a = w.node_values
    elif kind == "service":
        if not 0 <= i < len(w.service_intervals):
            raise ValueError("invalid service read")
        return w.service_intervals[i]
    else:
        raise ValueError("unsupported read")
    if not 0 <= i < len(a):
        raise ValueError("invalid resource read")
    return a[i], a[i]


def filter_worlds(feasible, read, value):
    """Condition on genuinely supplied exact observation; retain or narrow."""
    if feasible is None:
        return None
    value = integer(value)
    result = set()
    for w in feasible:
        lo, hi = interval(w, read)
        if not lo <= value <= hi:
            continue
        if read[0] == "service":
            r = list(w.service_intervals)
            r[read[1]] = (value, value)
            result.add(replace(w, service_intervals=tuple(r)))
        else:
            result.add(w)
    return tuple(result)


class BudgetExceeded(Exception):
    """The complete bounded read search could not finish."""


def plan(feasible, menu, *, max_cost=1, planning_budget=2000000):
    """Minimax one or two reads, baseline greedy widest-outcome same budget.

    No observation is actually acquired. A two-step policy is conditional on
    first measured exact value, and must not be executed speculatively. The
    strong baseline greedily chooses the greatest possible outcome count at
    each step. No statistical probabilities assigned.
    """
    max_cost, planning_budget = map(integer, (max_cost, planning_budget))
    if max_cost not in (1, 2) or not 0 <= planning_budget <= 5000000 or len(menu) > 24:
        raise ValueError("read planning bound")
    opts = []
    seen = set()
    for kind, i, cost in menu:
        i, cost = integer(i), integer(cost)
        r = (kind, i)
        if (
            kind not in ("resource", "node", "service")
            or i < 0
            or not 1 <= cost <= 2
            or r in seen
        ):
            raise ValueError("invalid menu")
        seen.add(r)
        opts.append((r, cost))
    before = summary(feasible)
    if before["status"] != "complete":
        return {
            "status": before["status"],
            "before": before,
            "recommended": None,
            "width_baseline": None,
        }
    visits = 0

    def partition(ws, r):
        nonlocal visits
        out = {}
        for w in ws:
            lo, hi = interval(w, r)
            visits += hi - lo + 1
            if visits > planning_budget:
                raise BudgetExceeded
            for value in range(lo, hi + 1):
                if r[0] == "service":
                    a = list(w.service_intervals)
                    a[r[1]] = (value, value)
                    u = replace(w, service_intervals=tuple(a))
                else:
                    u = w
                out.setdefault(value, set()).add(u)
        return {value: tuple(group) for value, group in out.items()}

    def cost(ws):
        out = summary(ws)
        return out["exposure_sets"], out["origin_sets"]

    def decide(ws, remaining, left, greedy=False):
        state = cost(ws)
        if state == (1, 1):
            return None, {}, state, 0.0
        allowed = [(r, c) for r, c in remaining if c <= left]
        if not allowed:
            return None, {}, state, 0.0
        parts = [(r, c, partition(ws, r)) for r, c in allowed]
        if greedy:
            parts = [max(parts, key=lambda p: (len(p[2]), -p[1], p[0]))]
        candidates = []
        for r, c, p in parts:
            worst = [0, 0]
            avg = 0.0
            follow = {}
            for value, sub in p.items():
                if left > c:
                    second, _, out, _ = decide(
                        sub,
                        [(rr, cc) for rr, cc in remaining if rr != r],
                        left - c,
                        greedy,
                    )
                    if second is not None:
                        follow[value] = second
                else:
                    out = cost(sub)
                worst[0] = max(worst[0], out[0])
                worst[1] = max(worst[1], out[1])
                avg += sum(out)
            candidates.append((tuple(worst), avg / len(p), c, r, follow))
        best = min(candidates, key=lambda p: (p[0], p[1], p[2], p[3]))
        return best[3], best[4], best[0], best[1]

    try:
        r, f, w, _ = decide(feasible, opts, max_cost)
        b, g, x, _ = decide(feasible, opts, max_cost, True)
    except BudgetExceeded:
        return {
            "status": "incomplete",
            "before": before,
            "recommended": None,
            "width_baseline": None,
        }
    return {
        "status": "complete",
        "before": before,
        "recommended": r,
        "followup": f,
        "width_baseline": b,
        "width_followup": g,
        "worst_exposure": w[0],
        "worst_origins": w[1],
        "baseline_worst_exposure": x[0],
        "baseline_worst_origins": x[1],
        "work": visits,
    }
