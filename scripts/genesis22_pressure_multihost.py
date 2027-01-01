"""Finite multi-host projection of the frozen two-source pressure scores."""

from __future__ import annotations

from itertools import combinations

import numpy as np

from scripts.genesis22_pressure_activation import node_pressure, service_pressure


def assess_multi(
    node_ref,
    node_current,
    cgroup_ref,
    cgroup_current,
    placement,
    limits,
    *,
    reference_verified=True,
    max_active_hosts=2,
):
    """Point conjunction and conservative competing support sets.

    This enumerates pressure hypotheses under the explicit two-source score
    contract. It does not certify causal harm, physical absence of stress, or
    source truth. Unknown topology/measurements remain unresolved.
    """
    result = {
        "point_set": None,
        "guard_set": None,
        "point_active": None,
        "guard_active": None,
        "must_hosts": (),
        "may_hosts": (),
        "supports": (),
        "state": "unresolved",
    }
    if not reference_verified:
        return result
    if type(max_active_hosts) is not int or not 1 <= max_active_hosts <= 2:
        raise ValueError("bounded profile allows one or two active origins")
    h = node_pressure(node_ref, node_current)
    if h is None:
        return result
    hcut = float(limits["node_cut"])
    scut = float(limits["service_cut"])
    if not np.isfinite(hcut) or not np.isfinite(scut) or hcut < 1 or scut < 0.25:
        raise ValueError("invalid frozen limits")
    node_above = h > hcut
    if not node_above.any():
        result.update(point_set=(), point_active=False)
    if placement is None:
        return result
    m = np.asarray(placement)
    if (
        m.ndim != 2
        or m.dtype.kind not in "biu"
        or m.shape[1] != len(h)
        or np.any((m != 0) & (m != 1))
        or not m.any(axis=1).all()
    ):
        raise ValueError("explicit complete observed incidence required")
    m = m.astype(bool, copy=False)
    s = service_pressure(cgroup_ref, cgroup_current)
    if s is None:
        return result
    if len(s) != len(m):
        raise ValueError("service and observed incidence mismatch")
    corroboration = np.array(
        [
            bool(m[:, host].any()) and bool(s[m[:, host]].max() > scut)
            for host in range(len(h))
        ]
    )
    must = set(np.flatnonzero(node_above & corroboration))
    may = set(np.flatnonzero(node_above | corroboration))
    result.update(must_hosts=tuple(sorted(must)), may_hosts=tuple(sorted(may)))
    if len(must) > max_active_hosts:
        result.update(state="outside_sparse_profile", point_set=None, point_active=None)
        return result

    def member_union(hosts):
        return tuple(np.flatnonzero(m[:, sorted(hosts)].any(axis=1)))

    result.update(point_set=member_union(must), point_active=bool(must))
    supports = tuple(
        hs
        for k in range(len(must), min(len(may), max_active_hosts) + 1)
        for hs in combinations(sorted(may), k)
        if must <= set(hs)
    )
    result.update(supports=supports, state="complete")
    sets = {member_union(v) for v in supports}
    if len(sets) == 1:
        result["guard_set"] = sets.pop()
    active = {bool(v) for v in supports}
    if len(active) == 1:
        result["guard_active"] = active.pop()
    return result
