"""Research-only host-pressure inference with observed pod placement.

No labels or intended-placement fields are used. Bounds describe observed
robust contrasts, not causal pressure or statistical confidence intervals.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json

import numpy as np

FIELDS = ("cpu_utilization_pct", "memory_utilization_pct")
FLOORS = np.array([1.0, 1.0])
ROSTER = "ea25fe34f120a233da1c0b55f620bd1d0752dd7fdd9724e95a3a742e01bded33"


def load_roster(cache):
    b = (cache / "roster.json").read_bytes()
    if hashlib.sha256(b).hexdigest() != ROSTER:
        raise ValueError("topology source mismatch")
    return json.loads(b)


def read(cache, row, kind):
    f = (cache / f"{int(row['alias'])}.{kind}").read_bytes()
    if hashlib.sha256(f).hexdigest() != row[kind]:
        raise ValueError("source member changed")
    return f.decode()


def raw_nodes(text):
    csvrows = list(csv.reader(io.StringIO(text)))
    header = csvrows[0]
    body = csvrows[1:]
    if not body or any(len(r) != len(header) for r in body):
        raise ValueError("incomplete node table")
    ticks = [int(x[0]) for x in body]
    if ticks != sorted(set(ticks)):
        raise ValueError("time order")
    pairs = {}
    for i, c in enumerate(header):
        if "_" not in c:
            continue
        node, key = c.split("_", 1)
        if key not in FIELDS:
            continue
        if (node, key) in pairs:
            raise ValueError("duplicate node channel")
        pairs[(node, key)] = np.array([float(r[i]) if r[i] else np.nan for r in body])
    nodes = sorted({n for n, _ in pairs})
    if not 2 <= len(nodes) <= 32:
        raise ValueError("bounded host profile requires observations")
    return (
        ticks,
        nodes,
        np.stack(
            [
                [pairs.get((n, k), np.full(len(ticks), np.nan)) for k in FIELDS]
                for n in nodes
            ]
        ),
    )


def observed_placement(text, services, nodes):
    """Project observed pod fields, never planned/special-role metadata."""
    m = {s: set() for s in services}
    obj = json.loads(text)
    if not isinstance(obj.get("pods"), list):
        raise TypeError("missing observed inventory")
    for pod in obj["pods"]:
        # No pod names, taints, role markers, intended mapping, interventions or
        # injected job identities ever enter the service incidence.
        membership = {
            pod.get(k) for k in ("faas_function", "kompose_service", "app")
        } & m.keys()
        if len(membership) > 1:
            raise ValueError("conflicting service ownership")
        if membership:
            if pod.get("node") not in nodes:
                raise ValueError("unobserved placement")
            m[next(iter(membership))].add(nodes.index(pod["node"]))
    if any(not v for v in m.values()):
        return None
    # Multi-host replicas: exposure semantics here only identify service with
    # ANY affected pod, not all replicas or a degraded service.
    return np.array(
        [[j in m[s] for j in range(len(nodes))] for s in services], dtype=bool
    )


def intervals(ref, x):
    """Robust window shift; keep missing channel as [-inf,+inf]."""
    ref, x = np.asarray(ref, dtype=float), np.asarray(x, dtype=float)
    if (
        ref.ndim != 3
        or x.ndim != 3
        or ref.shape[:2] != x.shape[:2]
        or ref.shape[1] != len(FIELDS)
        or min(ref.shape[-1], x.shape[-1]) < 3
    ):
        raise ValueError("node x typed channel x samples required")
    observed = np.isfinite(ref).all(axis=-1) & np.isfinite(x).all(axis=-1)
    lo = np.full(ref.shape[:2], -np.inf)
    hi = -lo.copy()
    median = np.full(ref.shape[:2], np.nan)
    for i, j in zip(*np.nonzero(observed), strict=True):
        a, b = ref[i, j], x[i, j]
        m = float(np.median(a))
        scale = max(FLOORS[j], 0.03 * abs(m), 1.4826 * float(np.median(np.abs(a - m))))
        low, mid, high = np.quantile(a, [0.2, 0.5, 0.8])
        l2, m2, h2 = np.quantile(b, [0.2, 0.5, 0.8])
        lo[i, j] = (l2 - high) / scale
        hi[i, j] = (h2 - low) / scale
        median[i, j] = (m2 - mid) / scale
    return lo.max(axis=1), hi.max(axis=1), median


def hypotheses(ref, x, placement, cut, *, reference_verified=True, max_active_hosts=2):
    """All possible hosts from declared score intervals; no strongest-host fiat.

    Hypotheses are consistent with the observed interval/cut comparison, not
    measurements of hidden physical resource intensities. Null competes.
    """
    if not reference_verified:
        return {"status": "unknown_reference", "exact": None}
    if not np.isfinite(cut) or cut < 0 or max_active_hosts not in (1, 2):
        raise ValueError("invalid cut/profile")
    lower, upper, points = intervals(ref, x)
    must = set(np.flatnonzero(lower > cut))
    may = set(np.flatnonzero(upper > cut))
    if len(must) > max_active_hosts:
        return {"status": "inconsistent_sparse_assumption", "exact": None}
    # Enumerate all candidate active subsets consistent with the intervals.
    from itertools import combinations

    supports = tuple(
        h
        for k in range(len(must), min(max_active_hosts, len(may)) + 1)
        for h in combinations(sorted(may), k)
        if must <= set(h)
    )
    result = {
        "status": "complete",
        "host_supports": supports,
        "exact": None,
        "must_hosts": tuple(sorted(must)),
        "may_hosts": tuple(sorted(may)),
        "points": points,
    }
    if not may:
        result["exact"] = ()
        return result
    if placement is None:
        return result
    placement = np.asarray(placement, dtype=bool)
    if (
        placement.ndim != 2
        or placement.shape[1] != len(lower)
        or not placement.any(axis=1).all()
    ):
        raise ValueError("unverified service incidence")
    possible = [
        tuple(np.flatnonzero(placement[:, list(h)].any(axis=1))) for h in supports
    ]
    if len(set(possible)) == 1:
        result["exact"] = possible[0]
    return result
