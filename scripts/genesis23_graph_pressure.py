"""Two-source pressure with sparse shared demand and verified service reachability.

Experimental threshold/profile only. A graph may license possible spillover;
it does not establish an actual propagation path, fault or physical harm.
"""

from __future__ import annotations

from itertools import combinations

import numpy as np

from scripts.genesis22_pressure_activation import pair_arrays, service_pressure


def sparse_node_pressure(ref, current, max_hosts=2):
    """Robust signed positive deviation after a sparse common-load envelope."""
    p = pair_arrays(ref, current, 2)
    if p is None:
        return None
    a, b = p
    if type(max_hosts) is not int or not 1 <= max_hosts <= 2 or len(a) <= max_hosts:
        raise ValueError("at least one independent non-origin host required")
    if np.any((a < 0) | (a > 100)) or np.any((b < 0) | (b > 100)):
        raise ValueError("node percentage units required")
    center = np.median(a, axis=-1)
    scale = np.maximum(
        np.maximum(1.0, 0.03 * np.abs(center)),
        1.4826 * np.median(np.abs(a - center[:, :, None]), axis=-1),
    )
    raw = (np.median(b, axis=-1) - center) / scale
    common = np.maximum(
        0.0, np.median(np.sort(raw, axis=0)[: len(raw) - max_hosts], axis=0)
    )
    # Positive direct contrast remains mandatory; no negative gauge inversion.
    return np.maximum(0.0, raw - common).max(axis=1)


def fit_limits(calibration, max_hosts=2):
    nodes = []
    services = []
    for nr, nc, sr, sc in calibration:
        h = sparse_node_pressure(nr, nc, max_hosts)
        s = service_pressure(sr, sc)
        if h is None or s is None:
            raise ValueError("incomplete healthy calibration")
        nodes.append(float(h.max()))
        services.append(float(s.max()))
    if len(nodes) < 8:
        raise ValueError("need at least eight independent healthy reference pairs")
    return {
        "node_cut": max(1.0, max(nodes)),
        "service_cut": max(0.25, max(services)),
        "max_hosts": max_hosts,
        "calibration_n": len(nodes),
    }


def closure(seed, adj):
    found = set(seed)
    todo = list(seed)
    while todo:
        u = todo.pop()
        for v in adj[u] - found:
            found.add(v)
            todo.append(v)
    return found


def assess(nr, nc, sr, sc, placement, edges, limits, *, reference_verified=True):
    """Compare local point conjunction and all graph-consistent alternatives."""
    r = {
        "point_set": None,
        "guard_set": None,
        "point_active": None,
        "guard_active": None,
        "supports": (),
        "state": "unresolved",
    }
    if not reference_verified:
        return r
    k = limits.get("max_hosts", 2)
    h = sparse_node_pressure(nr, nc, k)
    s = service_pressure(sr, sc)
    if h is None or s is None:
        return r
    hcut = float(limits["node_cut"])
    scut = float(limits["service_cut"])
    if not np.isfinite(hcut) or not np.isfinite(scut) or hcut < 1 or scut < 0.25:
        raise ValueError("invalid healthy calibration")
    n_active = set(np.flatnonzero(h > hcut))
    s_active = set(np.flatnonzero(s > scut))
    if not n_active and not s_active:
        r.update(point_set=(), point_active=False)
    if placement is None:
        return r
    m = np.asarray(placement)
    if (
        m.ndim != 2
        or m.dtype.kind not in "biu"
        or m.shape != (len(s), len(h))
        or np.any((m != 0) & (m != 1))
        or not m.any(axis=1).all()
    ):
        raise ValueError("verified complete service incidence required")
    m = m.astype(bool, copy=False)
    members = [set(np.flatnonzero(m[:, i])) for i in range(len(h))]
    point = {i for i in n_active if members[i] & s_active}

    def union(H):
        return set.union(*(members[i] for i in H)) if H else set()

    if len(point) <= k:
        r.update(point_set=tuple(sorted(union(point))), point_active=bool(point))
    if edges is None:
        return r
    adj = [set() for _ in range(len(s))]
    for u, v in edges:
        if (
            not isinstance(u, (int, np.integer))
            or isinstance(u, bool)
            or not isinstance(v, (int, np.integer))
            or isinstance(v, bool)
            or not 0 <= u < len(s)
            or not 0 <= v < len(s)
            or u == v
        ):
            raise ValueError("invalid verified directed service edge")
        adj[u].add(v)
    supports = []
    for count in range(min(len(n_active), k) + 1):
        for host_set in combinations(sorted(n_active), count):
            direct = union(host_set)
            reachable = closure(direct, adj)
            if not s_active <= reachable:
                continue
            # Global service coverage already binds any high service at an
            # excluded high-pressure host to plausible downstream reachability.
            supports.append(host_set)
    if not supports:
        r.update(state="inconsistent_threshold_model")
        return r
    sets = {tuple(sorted(union(a))) for a in supports}
    activity = {bool(a) for a in supports}
    r.update(
        supports=tuple(supports),
        state="complete",
        guard_set=next(iter(sets)) if len(sets) == 1 else None,
        guard_active=next(iter(activity)) if len(activity) == 1 else None,
    )
    return r
