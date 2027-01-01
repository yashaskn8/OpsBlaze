"""Resolution-first bounded structural evidence acquisition (offline).

Distinct feasible complete physical observation profiles have explicit equal
structural weight. This counts possibilities, never probabilities or actual
label frequencies. Actual measurements must be supplied independently.
"""
from __future__ import annotations

from functools import lru_cache

from scripts.genesis26_resource_effects import _band, _int, infer
from scripts.genesis28_target_control_acquisition import (
    State, _condition, _CONTROL_FIELDS, _SIMPLE_FIELDS, _CONTROL_CONDITIONS,
)


class _Limit(Exception):
    pass


def plan(
    topologies, edges, node_bands, service_bands, resource_bands,
    exposure_thresholds, effect_thresholds, susceptibility, service_loading,
    local_noise, menu, *, max_strength=3, max_faults=2,
    node_drift=(0, 2), service_drift=(0, 2), drift_difference=None,
    spill_denominator=2, max_reads=2, budget=5000000, max_profiles=20000,
):
    """Compare exact resolution-first, same-objective greedy and worst greedy.

    Profile weight is 1/N for each distinct full feasible observable vector.
    The integer objective maximizes exactly resolved effect/exposure/origin
    profile counts, then minimizes sums of alternatives and actual path
    read counts over those same profiles. No probabilistic interpretation.
    """
    max_reads, budget, max_strength, max_faults, spill_denominator = map(
        _int, (max_reads, budget, max_strength, max_faults, spill_denominator)
    )
    max_profiles = _int(max_profiles)
    if not 0 <= max_reads <= 2 or not 0 <= budget <= 5000000 or not 1 <= max_profiles <= 20000:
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
        "worst_greedy": None, "profile_count": None, "full_resolution_ceiling": None,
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


    # A complete structural observation profile is a distinct vector of all
    # eligible physical scalar action values, not a sample or hidden label.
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
    resolved_keys = ("resolved_effect_profiles", "resolved_exposure_profiles",
                     "resolved_origin_profiles")
    residual_keys = ("residual_effect_sum", "residual_exposure_sum", "residual_origin_sum")
    worst_keys = ("worst_effect", "worst_exposure", "worst_origins")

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
            # Exact full-vector support must agree with each conditional
            # marginal: every feasible read value has at least one complete
            # vector, and each complete vector gives a feasible value.
            if set(subset) != set(p):
                raise _Limit
            yield name, {v: (p[v], tuple(subset[v])) for v in p}

    def leaf(s, ids):
        n = len(ids)
        ns = counts(s)
        return {
            "action": None, "children": {}, "projection": projection(s),
            "profile_count": n,
            **{key: n * int(v == 1) for key, v in zip(resolved_keys, ns, strict=True)},
            **{key: n * v for key, v in zip(residual_keys, ns, strict=True)},
            **dict(zip(worst_keys, ns, strict=True)),
            "profile_read_sum": 0, "max_reads": 0,
        }

    def branch(s, name, ids, children):
        tick(len(children))
        n = len(ids)
        if sum(c["profile_count"] for c in children.values()) != n:
            raise _Limit
        return {
            "action": name, "children": children, "projection": projection(s),
            "profile_count": n,
            **{k: sum(v[k] for v in children.values()) for k in (*resolved_keys, *residual_keys)},
            **{k: max(v[k] for v in children.values()) for k in worst_keys},
            "profile_read_sum": n + sum(v["profile_read_sum"] for v in children.values()),
            "max_reads": 1 + max(v["max_reads"] for v in children.values()),
        }

    def objective(tree):
        return tuple(-tree[k] for k in resolved_keys) + tuple(
            tree[k] for k in residual_keys) + (tree["profile_read_sum"],)

    @lru_cache(maxsize=None)
    def best(s, names, ids, left):
        tick()
        winner = leaf(s, ids)
        if not left or counts(s) == (1, 1, 1):
            return winner
        for name, p in choices(s, names, ids):
            rest = tuple(n for n in names if n != name)
            candidate = branch(s, name, ids, {
                v: best(child, rest, group, left - 1) for v, (child, group) in p.items()
            })
            if objective(candidate) < objective(winner):
                winner = candidate
        return winner

    def greedy_tree(s, names, ids, left, worst=False):
        if not left or counts(s) == (1, 1, 1):
            return leaf(s, ids)
        opts = list(choices(s, names, ids))
        if not opts:
            return leaf(s, ids)

        def key(item):
            name, p = item
            immediate = branch(s, name, ids, {v: leaf(child, group)
                for v, (child, group) in p.items()})
            primary = tuple(immediate[k] for k in worst_keys) if worst else objective(immediate)
            return primary + (-len(p), name)

        # Strong greedy always spends an informative available reading if
        # unresolved, even when one step alone cannot reduce ambiguity.
        name, p = min(opts, key=key)
        rest = tuple(n for n in names if n != name)
        return branch(s, name, ids, {v: greedy_tree(child, rest, group, left - 1, worst)
            for v, (child, group) in p.items()})

    try:
        before = projection(start)
        if before["status"] != "complete":
            return {**empty, "status": before["status"], "before": before, "work": work}
        enumerate_profiles(start, 0, ())
        ids = tuple(range(len(profiles)))
        if not ids:
            raise _Limit
        optimal = best(start, remaining, ids, max_reads)
        greedy = greedy_tree(start, remaining, ids, max_reads)
        worst = greedy_tree(start, remaining, ids, max_reads, True)
    except _Limit:
        return {**empty, "work": work}
    return {
        **empty, "status": "complete", "before": before,
        "profile_count": len(profiles), "full_resolution_ceiling": tuple(ceiling),
        "optimal": optimal, "greedy": greedy, "worst_greedy": worst, "work": work,
    }
