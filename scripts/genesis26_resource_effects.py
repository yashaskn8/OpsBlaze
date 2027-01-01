"""Bounded counterfactual resource-effect assurance, not passive fault detection.

All resource membership, susceptibility, noise, loadings and possible spill
bounds are explicitly supplied assumptions. Exact effects are conditional on
this finite model and do not identify independently verified real victims.
"""

from __future__ import annotations

from itertools import combinations, product
from operator import index


class _Limit(Exception):
    pass


def _int(x):
    if isinstance(x, bool):
        raise TypeError("integer units required")
    return index(x)


def _band(value, lower=-128, upper=128, *, optional=False):
    if value is None and optional:
        return None
    lo, hi = map(_int, value)
    if not lower <= lo <= hi <= upper:
        raise ValueError("invalid band")
    return lo, hi


def _projection(signatures):
    """Preserve full relational triples and separate endpoint supports."""
    signatures = tuple(sorted(signatures))
    if not signatures:
        return {"status": "inconsistent", "signatures": (), "exposure_sets": 0,
                "origin_sets": 0, "effect_sets": 0, "exact_exposure": None,
                "exact_origin": None, "exact_effect": None,
                "possible_effect": None, "necessary_effect": None}
    exposure = {x[0] for x in signatures}
    origin = {x[1] for x in signatures}
    effect = {x[2] for x in signatures}
    return {
        "status": "complete",
        "signatures": signatures,
        "exposure_sets": len(exposure),
        "origin_sets": len(origin),
        "effect_sets": len(effect),
        "exact_exposure": next(iter(exposure)) if len(exposure) == 1 else None,
        "exact_origin": next(iter(origin)) if len(origin) == 1 else None,
        "exact_effect": next(iter(effect)) if len(effect) == 1 else None,
        "possible_effect": tuple(sorted(set.union(*map(set, effect)))),
        "necessary_effect": tuple(sorted(set.intersection(*map(set, effect)))),
    }


def infer(
    topologies, edges, node_bands, service_bands, resource_bands,
    exposure_thresholds, effect_thresholds, susceptibility, service_loading,
    local_noise, *, max_strength=3, max_faults=2,
    node_drift=(0, 2), service_drift=(0, 2), drift_difference=None,
    spill_denominator=2, budget=200000,
):
    """All joint feasible supports versus a same-information local relaxation.

    x: sparse resource pressure, A: possible co-location matrix.
    Node delta = x + shared d. Direct pressure p=A*x.
    Direct effect h_i=s_i*p_i for allowable susceptibility s_i.
    m_i=h_i+spill_i; 0<=spill_i<=floor(sum(c_ui*h_u)/denom).
    Service delta y_i=m_i+loading_i*shared e+local_noise_i.
    Removing all x at unchanged demand/noise removes every m_i in this model.
    Exposure is p_i>=declared exposure threshold, effect is
    m_i>=declared effect threshold, origins are resources with positive x.
    Optional independently supplied e-d bands couple the nuisance terms.

    Factorized baseline preserves joint exposure/origin signatures but allows
    each service to satisfy observation independently under that signature
    (possibly with different latent topology, pressures, response or drift).
    The exact candidate requires a single shared world for all observations.
    Neither assigns probabilities or confirms effects outside this contract.
    """
    max_strength, max_faults, spill_denominator, budget = map(
        _int, (max_strength, max_faults, spill_denominator, budget)
    )
    nb, sb, rb = (
        tuple(_band(b, optional=True) for b in population)
        for population in (node_bands, service_bands, resource_bands)
    )
    nr, ns = len(nb), len(sb)
    if (not 1 <= nr <= 12 or not 1 <= ns <= 12 or len(rb) != nr
            or not 1 <= max_strength <= 5 or not 0 <= max_faults <= 2
            or not 1 <= spill_denominator <= 16 or not 0 <= budget <= 200000):
        raise ValueError("domain bound exceeded")
    t = tuple(dict.fromkeys(tuple(tuple(map(_int, row)) for row in a) for a in topologies))
    if not 1 <= len(t) <= 8 or any(
        len(a) != ns or any(len(row) != nr or any(v not in (0, 1) for v in row) for row in a)
        for a in t
    ):
        raise ValueError("invalid topology alternatives")
    q, q_effect, loading = (
        tuple(map(_int, v)) for v in (exposure_thresholds, effect_thresholds, service_loading)
    )
    sus = tuple(_band(v, 0, 3) for v in susceptibility)
    noise = tuple(_band(v, -8, 8) for v in local_noise)
    if (not all(len(v) == ns for v in (q, q_effect, loading, sus, noise))
            or any(not 1 <= v <= 16 for v in q)
            or any(not 1 <= v <= 64 for v in q_effect)
            or any(not 0 <= v <= 4 for v in loading)):
        raise ValueError("invalid effect semantics")
    d0, d1 = _band(node_drift, -8, 8)
    e0, e1 = _band(service_drift, -8, 8)
    diff = _band(drift_difference, optional=True)
    incoming = [[] for _ in range(ns)]
    seen = set()
    for u, v, coefficient in edges:
        u, v, coefficient = map(_int, (u, v, coefficient))
        if (not 0 <= u < ns or not 0 <= v < ns or u == v
                or not 0 <= coefficient <= 4 or (u, v) in seen):
            raise ValueError("invalid transport edge")
        seen.add((u, v))
        incoming[v].append((u, coefficient))
    work = 0

    def tick(n=1):
        nonlocal work
        work += n
        if work > budget:
            raise _Limit

    def observed(values, bounds):
        return all(b is None or b[0] <= v <= b[1] for v, b in zip(values, bounds, strict=True))

    def support(mask):
        # 1: below threshold; 2: at/above; 3: both. No assignment for 0.
        for flags in product(*(tuple(v for v in (0, 1) if m & (1 << v)) for m in mask)):
            tick()
            yield tuple(i for i, v in enumerate(flags) if v)

    joint = set()
    local = {}
    try:
        for k in range(min(nr, max_faults) + 1):
            for origin in combinations(range(nr), k):
                for strengths in product(range(1, max_strength + 1), repeat=k):
                    tick()
                    w = dict(zip(origin, strengths, strict=True))
                    x = tuple(w.get(i, 0) for i in range(nr))
                    if not observed(x, rb):
                        continue
                    for d in range(d0, d1 + 1):
                        tick()
                        if not observed(tuple(v + d for v in x), nb):
                            continue
                        for a in t:
                            tick()
                            p = tuple(sum(row[j] * v for j, v in w.items()) for row in a)
                            exposure = tuple(i for i, v in enumerate(p) if v >= q[i])
                            signature = exposure, origin
                            marginal = local.setdefault(signature, [0] * ns)
                            # If p_i=0, all susceptibilities give the same h_i.
                            response_range = tuple(
                                tuple(range(lo * pressure, hi * pressure + 1, pressure))
                                if pressure else (0,)
                                for pressure, (lo, hi) in zip(p, sus, strict=True)
                            )
                            for h in product(*response_range):
                                tick()
                                caps = tuple(sum(c * h[u] for u, c in inc) // spill_denominator
                                             for inc in incoming)
                                for e in range(e0, e1 + 1):
                                    tick()
                                    if diff is not None and not diff[0] <= e - d <= diff[1]:
                                        continue
                                    flags = []
                                    for i, (effect, cap, band, n) in enumerate(
                                        zip(h, caps, sb, noise, strict=True)
                                    ):
                                        lo, hi = effect, effect + cap
                                        if band is not None:
                                            lo = max(lo, band[0] - loading[i] * e - n[1])
                                            hi = min(hi, band[1] - loading[i] * e - n[0])
                                        mask = 0
                                        if lo <= hi:
                                            mask = int(lo < q_effect[i]) | (2 * int(hi >= q_effect[i]))
                                        flags.append(mask)
                                        marginal[i] |= mask
                                    if all(flags):
                                        joint.update((exposure, origin, y) for y in support(flags))
        factorized = set()
        for (exposure, origin), masks in local.items():
            if all(masks):
                factorized.update((exposure, origin, y) for y in support(masks))
    except _Limit:
        return {"status": "incomplete", "joint": None, "factorized": None, "work": work}
    return {"status": "complete", "joint": _projection(joint),
            "factorized": _projection(factorized), "work": work}
