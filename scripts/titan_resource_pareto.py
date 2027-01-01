"""Endpoint-aware bounded structural resource evidence acquisition (offline).

Reuses the exact validated model, bounds, and feasible profile semantics of
`genesis29_resolution_acquisition`, but optimizes explicitly over any chosen
endpoint priority tuple (subset/permutation of `effect`, `exposure`, `origin`)
before minimizing expected read count across feasible profiles.

Preserves `target_recovery_causal_resource.py` and `genesis29_resolution_acquisition.py`
unchanged. Eliminates the silent tradeoff where stopping for `effect` alone
unknowingly discards `origin` or `exposure` resolution.
"""

from __future__ import annotations

from functools import lru_cache

from scripts.genesis26_resource_effects import _band, _int, infer
from scripts.genesis28_target_control_acquisition import (
    _CONTROL_CONDITIONS,
    _CONTROL_FIELDS,
    _SIMPLE_FIELDS,
    State,
    _condition,
)

VALID_ENDPOINTS = ("effect", "exposure", "origin")
_RESOLVED_KEY = {
    "effect": "resolved_effect_profiles",
    "exposure": "resolved_exposure_profiles",
    "origin": "resolved_origin_profiles",
}
_RESIDUAL_KEY = {
    "effect": "residual_effect_sum",
    "exposure": "residual_exposure_sum",
    "origin": "residual_origin_sum",
}
_WORST_KEY = {
    "effect": "worst_effect",
    "exposure": "worst_exposure",
    "origin": "worst_origins",
}


class _Limit(Exception):
    pass


def plan_for_objectives(
    topologies,
    edges,
    node_bands,
    service_bands,
    resource_bands,
    exposure_thresholds,
    effect_thresholds,
    susceptibility,
    service_loading,
    local_noise,
    menu,
    *,
    objectives: tuple[str, ...] = ("effect", "exposure", "origin"),
    max_strength=3,
    max_faults=2,
    node_drift=(0, 2),
    service_drift=(0, 2),
    drift_difference=None,
    spill_denominator=2,
    max_reads=2,
    budget=5000000,
    max_profiles=20000,
):
    """Exact bounded acquisition optimizing the requested endpoint priorities then reads."""
    if (
        type(objectives) is not tuple
        or not objectives
        or len(set(objectives)) != len(objectives)
        or any(ep not in VALID_ENDPOINTS for ep in objectives)
    ):
        raise ValueError("objectives must be a non-empty unique tuple from effect/exposure/origin")

    max_reads, budget, max_strength, max_faults, spill_denominator = map(
        _int, (max_reads, budget, max_strength, max_faults, spill_denominator)
    )
    max_profiles = _int(max_profiles)
    if not 0 <= max_reads <= 2 or not 0 <= budget <= 5000000 or not 1 <= max_profiles <= 20000:
        raise ValueError("read planning bound")

    topology = tuple(tuple(tuple(map(_int, row)) for row in a) for a in topologies)
    edges = tuple(tuple(map(_int, a)) for a in edges)
    q, q_effect, load = (
        tuple(map(_int, a)) for a in (exposure_thresholds, effect_thresholds, service_loading)
    )
    sus = tuple(_band(b, 0, 3) for b in susceptibility)
    noise = tuple(_band(b, -8, 8) for b in local_noise)
    start = State(
        *(
            tuple(_band(v, optional=True) for v in a)
            for a in (node_bands, service_bands, resource_bands)
        ),
        _band(node_drift, -8, 8),
        _band(service_drift, -8, 8),
        _band(drift_difference, optional=True),
    )
    nr, ns = len(start.node), len(start.service)

    def evaluate(s, available):
        return infer(
            topology,
            edges,
            s.node,
            s.service,
            s.resource,
            q,
            q_effect,
            sus,
            load,
            noise,
            max_strength=max_strength,
            max_faults=max_faults,
            node_drift=s.node_drift,
            service_drift=s.service_drift,
            drift_difference=s.difference,
            spill_denominator=spill_denominator,
            budget=min(200000, available),
        )

    evaluate(start, 0)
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
            if set(m) != _CONTROL_FIELDS or any(
                type(m[k]) is not bool for k in _CONTROL_CONDITIONS
            ):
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
        "status": "incomplete",
        "objectives": objectives,
        "before": None,
        "optimal": None,
        "profile_count": None,
        "full_resolution_ceiling": None,
        "unavailable_actions": tuple(sorted(unavailable)),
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

    def target_done(s):
        p = projection(s)
        return all(p[ep + "_sets"] == 1 for ep in objectives)

    def bounds(s, name):
        kind, i, g, b = actions[name]
        if kind == "node":
            return s.node[i] or (s.node_drift[0], s.node_drift[1] + max_strength)
        if kind == "resource":
            return s.resource[i] or (0, max_strength)
        if kind == "service":
            return s.service[i] or (
                load[i] * s.service_drift[0] + noise[i][0],
                max_m[i] + load[i] * s.service_drift[1] + noise[i][1],
            )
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

    profiles = []
    ceiling = [0, 0, 0]

    def enumerate_profiles(s, i, prefix):
        tick()
        if i == len(remaining):
            if len(profiles) >= max_profiles:
                raise _Limit
            profiles.append(prefix)
            for j, n in enumerate(counts(s)):
                ceiling[j] += int(n == 1)
            return
        p = partitions(s, remaining[i])
        if not p:
            raise _Limit
        for value, child in p.items():
            enumerate_profiles(child, i + 1, prefix + (value,))

    positions = {name: i for i, name in enumerate(remaining)}
    resolved_keys = tuple(_RESOLVED_KEY[ep] for ep in VALID_ENDPOINTS)
    residual_keys = tuple(_RESIDUAL_KEY[ep] for ep in VALID_ENDPOINTS)
    worst_keys = tuple(_WORST_KEY[ep] for ep in VALID_ENDPOINTS)
    obj_resolved = tuple(_RESOLVED_KEY[ep] for ep in objectives)
    obj_residual = tuple(_RESIDUAL_KEY[ep] for ep in objectives)

    def choices(s, names, ids):
        for name in names:
            p = partitions(s, name)
            if len(p) <= 1 or not any(child != s for child in p.values()):
                continue
            subset = {}
            pos = positions[name]
            tick(len(ids))
            for i in ids:
                subset.setdefault(profiles[i][pos], []).append(i)
            if set(subset) != set(p):
                raise _Limit
            yield name, {v: (p[v], tuple(subset[v])) for v in p}

    def leaf(s, ids):
        n = len(ids)
        ns = counts(s)
        return {
            "action": None,
            "children": {},
            "projection": projection(s),
            "profile_count": n,
            **{key: n * int(v == 1) for key, v in zip(resolved_keys, ns, strict=True)},
            **{key: n * v for key, v in zip(residual_keys, ns, strict=True)},
            **dict(zip(worst_keys, ns, strict=True)),
            "profile_read_sum": 0,
            "max_reads": 0,
        }

    def branch(s, name, ids, children):
        tick(len(children))
        n = len(ids)
        if sum(c["profile_count"] for c in children.values()) != n:
            raise _Limit
        return {
            "action": name,
            "children": children,
            "projection": projection(s),
            "profile_count": n,
            **{k: sum(v[k] for v in children.values()) for k in (*resolved_keys, *residual_keys)},
            **{k: max(v[k] for v in children.values()) for k in worst_keys},
            "profile_read_sum": n + sum(v["profile_read_sum"] for v in children.values()),
            "max_reads": 1 + max(v["max_reads"] for v in children.values()),
        }

    def objective(tree):
        return (
            tuple(-tree[k] for k in obj_resolved)
            + tuple(tree[k] for k in obj_residual)
            + (tree["profile_read_sum"],)
        )

    @lru_cache(maxsize=None)
    def best(s, names, ids, left):
        tick()
        winner = leaf(s, ids)
        if not left or target_done(s):
            return winner
        for name, p in choices(s, names, ids):
            rest = tuple(n for n in names if n != name)
            candidate = branch(
                s,
                name,
                ids,
                {v: best(child, rest, group, left - 1) for v, (child, group) in p.items()},
            )
            if objective(candidate) < objective(winner):
                winner = candidate
        return winner

    try:
        before = projection(start)
        if before["status"] != "complete":
            return {**empty, "status": before["status"], "before": before, "work": work}
        enumerate_profiles(start, 0, ())
        ids = tuple(range(len(profiles)))
        if not ids:
            raise _Limit
        optimal = best(start, remaining, ids, max_reads)
    except _Limit:
        return {**empty, "work": work}
    return {
        **empty,
        "status": "complete",
        "before": before,
        "profile_count": len(profiles),
        "full_resolution_ceiling": tuple(ceiling),
        "optimal": optimal,
        "work": work,
    }
