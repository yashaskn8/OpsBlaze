"""Bounded exact planning for physically supplied contemporaneous observations.

Without a genuine observation, none of the possible outcomes is selected.
Reference controls require declared stable same-window conditions, calibration,
no direct exposure and no spill. This module does not authenticate declarations.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache

from scripts.genesis26_resource_effects import _band, _int, infer


class _Limit(Exception):
    pass


@dataclass(frozen=True)
class State:
    node: tuple
    service: tuple
    resource: tuple
    node_drift: tuple
    service_drift: tuple
    difference: tuple | None


_CONTROL_FIELDS = frozenset({
    "name", "kind", "loading", "noise", "nonexposed", "no_spill",
    "same_window", "calibration_verified",
})
_SIMPLE_FIELDS = frozenset({"name", "kind", "index"})
_CONTROL_CONDITIONS = ("nonexposed", "no_spill", "same_window", "calibration_verified")


def _condition(state, action, value):
    kind, i, g, noise = action
    if kind in ("node", "service", "resource"):
        fields = list(getattr(state, kind))
        if fields[i] is not None and not fields[i][0] <= value <= fields[i][1]:
            return None
        fields[i] = (value, value)
        return replace(state, **{kind: tuple(fields)})
    field = "service_drift" if kind == "demand_reference" else "node_drift"
    a, b = getattr(state, field)
    # Exact integer inverse of c=g*demand+independently bounded control noise.
    lo = max(a, -((noise[1] - value) // g))
    hi = min(b, (value - noise[0]) // g)
    if lo > hi:
        return None
    return replace(state, **{field: (lo, hi)})


def plan(
    topologies, edges, node_bands, service_bands, resource_bands,
    exposure_thresholds, effect_thresholds, susceptibility, service_loading,
    local_noise, menu, *, max_strength=3, max_faults=2,
    node_drift=(0, 2), service_drift=(0, 2), drift_difference=None,
    spill_denominator=2, max_reads=2, budget=2000000,
):
    """Exact minimax adaptive unit-read policy versus greedy and arbitrary reads.

    Outcomes are actual measured scalar values from supplied lawful control
    sources. No direct effect or latent parameter can be selected as a read.
    Work bounded; if any matched policy incomplete, no policy is published.
    """
    max_reads, budget, max_strength, max_faults, spill_denominator = map(
        _int, (max_reads, budget, max_strength, max_faults, spill_denominator)
    )
    if not 0 <= max_reads <= 2 or not 0 <= budget <= 2000000:
        raise ValueError("read planning bound")
    topology = tuple(tuple(tuple(map(_int, row)) for row in a) for a in topologies)
    edges = tuple(tuple(map(_int, a)) for a in edges)
    q, q_effect, load = (tuple(map(_int, a)) for a in (
        exposure_thresholds, effect_thresholds, service_loading))
    sus = tuple(_band(b, 0, 3) for b in susceptibility)
    noise = tuple(_band(b, -8, 8) for b in local_noise)
    start = State(
        *(tuple(_band(v, optional=True) for v in a)
          for a in (node_bands, service_bands, resource_bands)),
        _band(node_drift, -8, 8), _band(service_drift, -8, 8),
        _band(drift_difference, optional=True),
    )
    nr, ns = len(start.node), len(start.service)

    def evaluate(s, available):
        return infer(
            topology, edges, s.node, s.service, s.resource, q, q_effect,
            sus, load, noise, max_strength=max_strength, max_faults=max_faults,
            node_drift=s.node_drift, service_drift=s.service_drift,
            drift_difference=s.difference, spill_denominator=spill_denominator,
            budget=min(200000, available),
        )

    # Validate the underlying original model before deriving outcome bounds.
    evaluate(start, 0)
    # Conservative upper effect bounds from the declared finite topology and
    # transport model. Missing service observations outside the supported
    # numerical range are not offered as completely qualified actions.
    max_h = tuple(
        max(min(sum(a[i]), max_faults) * max_strength for a in topology) * sus[i][1]
        for i in range(ns)
    )
    max_m = tuple(
        max_h[i] + sum(c * max_h[u] for u, v, c in edges if v == i) // spill_denominator
        for i in range(ns)
    )
    actions = {}
    seen = set()
    unavailable = []
    for m in menu:
        if len(seen) >= 12 or not isinstance(m, dict):
            raise ValueError("read menu bound")
        name, kind = m.get("name"), m.get("kind")
        if not isinstance(name, str) or not name or len(name) > 64 or name in seen:
            raise ValueError("invalid action identity")
        seen.add(name)
        if kind in ("node", "resource", "service"):
            if set(m) != _SIMPLE_FIELDS:
                raise ValueError("invalid measurement declaration")
            i = _int(m["index"])
            if not 0 <= i < (ns if kind == "service" else nr):
                raise ValueError("invalid measurement index")
            if kind == "service" and start.service[i] is None:
                low = load[i] * start.service_drift[0] + noise[i][0]
                high = max_m[i] + load[i] * start.service_drift[1] + noise[i][1]
                if not -128 <= low <= high <= 128:
                    unavailable.append(name)
                    continue
            actions[name] = kind, i, 0, None
        elif kind in ("demand_reference", "node_reference"):
            if set(m) != _CONTROL_FIELDS or any(type(m[k]) is not bool for k in _CONTROL_CONDITIONS):
                raise ValueError("invalid control declaration")
            g, b = _int(m["loading"]), _band(m["noise"], -8, 8)
            if not 1 <= g <= 4:
                raise ValueError("invalid control calibration")
            if not all(m[k] for k in _CONTROL_CONDITIONS):
                unavailable.append(name)
                continue
            actions[name] = kind, 0, g, b
        else:
            raise ValueError("unsupported observable")
    remaining = tuple(sorted(actions))
    empty = {
        "status": "incomplete", "before": None, "optimal": None, "greedy": None,
        "arbitrary": None, "unavailable_actions": tuple(sorted(unavailable)),
    }
    work = 0

    def tick(n=1):
        nonlocal work
        work += n
        if work > budget:
            raise _Limit

    @lru_cache(maxsize=None)
    def projection(s):
        tick()
        r = evaluate(s, budget - work)
        tick(r["work"])
        if r["status"] != "complete":
            raise _Limit
        return r["joint"]

    def counts(s):
        p = projection(s)
        return p["effect_sets"], p["exposure_sets"], p["origin_sets"]

    def bounds(s, name):
        kind, i, g, b = actions[name]
        if kind == "node":
            return s.node[i] or (s.node_drift[0], s.node_drift[1] + max_strength)
        if kind == "resource":
            return s.resource[i] or (0, max_strength)
        if kind == "service":
            return s.service[i] or (load[i] * s.service_drift[0] + noise[i][0],
                                   max_m[i] + load[i] * s.service_drift[1] + noise[i][1])
        drift = s.service_drift if kind == "demand_reference" else s.node_drift
        return g * drift[0] + b[0], g * drift[1] + b[1]

    @lru_cache(maxsize=None)
    def partitions(s, name):
        lo, hi = bounds(s, name)
        out = {}
        for value in range(lo, hi + 1):
            tick()
            narrowed = _condition(s, actions[name], value)
            if narrowed is not None and projection(narrowed)["status"] == "complete":
                out[value] = narrowed
        return out

    def choices(s, names):
        # Conditions are exhaustive: a one-possible-outcome read has no
        # information value (the current finite model already implies it).
        for name in names:
            p = partitions(s, name)
            if len(p) > 1 and any(child != s for child in p.values()):
                yield name, p

    @lru_cache(maxsize=None)
    def possible(s, names, left, e, x, o):
        tick()
        n = counts(s)
        if all(actual <= limit for actual, limit in zip(n, (e, x, o), strict=True)):
            return None
        if left:
            for name, p in choices(s, names):
                rest = tuple(n for n in names if n != name)
                if all(possible(child, rest, left - 1, e, x, o) is not False
                       for child in p.values()):
                    return name
        return False

    def first(low, high, probe):
        while low < high:
            mid = (low + high) // 2
            if probe(mid):
                high = mid
            else:
                low = mid + 1
        return low

    def leaf(s):
        e, x, o = counts(s)
        return {"action": None, "children": {}, "projection": projection(s),
                "worst_effect": e, "worst_exposure": x, "worst_origins": o, "max_reads": 0}

    def branch(s, name, children):
        tick(len(children))
        return {"action": name, "children": children, "projection": projection(s),
                **{k: max(v[k] for v in children.values()) for k in (
                    "worst_effect", "worst_exposure", "worst_origins")},
                "max_reads": 1 + max(v["max_reads"] for v in children.values())}

    def optimal_tree(s, names, left, e, x, o):
        name = possible(s, names, left, e, x, o)
        if name is False:
            raise AssertionError("infeasible optimal tree")
        if name is None:
            return leaf(s)
        rest = tuple(n for n in names if n != name)
        return branch(s, name, {
            value: optimal_tree(child, rest, left - 1, e, x, o)
            for value, child in partitions(s, name).items()
        })

    def greedy_tree(s, names, left, arbitrary=False):
        if not left or counts(s) == (1, 1, 1):
            return leaf(s)
        opts = list(choices(s, names))
        if not opts:
            return leaf(s)

        def objective(item):
            name, p = item
            ns = tuple(counts(child) for child in p.values())
            return tuple(max(v[i] for v in ns) for i in range(3)) + (-len(p), name)

        name, p = opts[0] if arbitrary else min(opts, key=objective)
        rest = tuple(n for n in names if n != name)
        return branch(s, name, {v: greedy_tree(c, rest, left - 1, arbitrary)
                                for v, c in p.items()})

    try:
        before = projection(start)
        if before["status"] != "complete":
            return {**empty, "status": before["status"], "before": before, "work": work}
        e0, x0, o0 = counts(start)
        e = first(1, e0, lambda v: possible(start, remaining, max_reads, v, x0, o0) is not False)
        x = first(1, x0, lambda v: possible(start, remaining, max_reads, e, v, o0) is not False)
        o = first(1, o0, lambda v: possible(start, remaining, max_reads, e, x, v) is not False)
        used = first(0, max_reads, lambda v: possible(start, remaining, v, e, x, o) is not False)
        optimum = optimal_tree(start, remaining, used, e, x, o)
        greedy = greedy_tree(start, remaining, max_reads)
        arbitrary = greedy_tree(start, remaining, max_reads, True)
    except _Limit:
        return {**empty, "work": work}
    return {**empty, "status": "complete", "before": before,
            "optimal": optimum, "greedy": greedy, "arbitrary": arbitrary, "work": work}
