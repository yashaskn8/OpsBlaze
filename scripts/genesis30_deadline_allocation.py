"""Offline rolling-deadline allocation of already predicted episode mass.

Only the current issue-day roster, risks, capacity and previously issued
warnings determine the current decision. Future issue capacity is a
hypothetical repeated current capacity, not a future observation.
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import linear_sum_assignment

from scripts.genesis20_warning_guard import _calendar, _integers


def allocate(ids, day, ties, event_mass, slots, *, horizon=3, max_cells=8_000_000):
    """Exact current-roster rolling assignment, conditional on current risk.

    event_mass[row,k] is the supplied, as-of unconditional event probability
    mass on day k+1 given that the device is currently observed and alive.
    Each currently eligible warning consumes one current slot and covers the
    following horizon days. A virtual issue at offset k cannot capture earlier
    event mass. Maximize prospective captured mass across distinct devices
    within this fixed current horizon. Only today's assignment is executed.

    This is a deterministic planning scenario, not an optimality claim about
    unknown future telemetry, future roster or actual future capacity.
    """
    ids, day, slots = _calendar(ids, day, slots, horizon)
    ties = _integers(ties)
    n = len(ids)
    if len(ties) != n:
        raise ValueError("tie key count differs")
    if (isinstance(max_cells, (bool, np.bool_))
            or not isinstance(max_cells, (int, np.integer))
            or not 0 <= max_cells <= 8_000_000):
        raise ValueError("assignment work bound")
    mass = np.asarray(event_mass)
    if mass.shape != (n, horizon) or mass.dtype.kind not in "fiu":
        raise ValueError("invalid event mass matrix")
    mass = mass.astype(np.float64)
    if (not np.isfinite(mass).all() or np.any(mass < 0)
            or np.any(mass.sum(axis=1) > 1.0 + 1e-12)):
        raise ValueError("invalid prospective event mass")
    _, ti = np.unique(ties, return_inverse=True)
    if len(np.unique(ti * len(slots) + day)) != n:
        raise ValueError("colliding same-day tie key")
    seq = np.argsort(ids, kind="stable")
    if np.any((ids[seq][1:] == ids[seq][:-1]) & (ties[seq][1:] != ties[seq][:-1])):
        raise ValueError("unstable tie key within device epoch")
    _, inverse = np.unique(ids, return_inverse=True)
    last = np.full(len(np.unique(inverse)), -horizon, np.int32)
    by_day = np.argsort(day, kind="stable")
    offsets = np.concatenate(([0], np.cumsum(np.bincount(day, minlength=len(slots)))))
    planned = np.full(len(slots), np.nan, dtype=np.float64)
    issued = []
    for t, quota in enumerate(slots):
        rows = by_day[offsets[t]:offsets[t + 1]]
        if not len(rows) or not quota:
            continue
        # No future roster or capacity enters the local assignment.
        b = min(int(quota), len(rows))
        earliest = np.maximum(0, last[inverse[rows]] + horizon - t)
        current = min(b, int(np.count_nonzero(earliest == 0)))
        if not current:
            continue
        sizes = (current,) + (b,) * (horizon - 1)
        total = sum(sizes)
        suffix = np.cumsum(mass[rows, ::-1], axis=1)[:, ::-1]

        # Keeping the best total distinct eligible candidates per issue
        # offset is exact: any assignment using a strictly worse excluded
        # device can replace it by one retained for that offset and unused
        # by the at-most-total assigned devices.
        shortlist = []
        for k in range(horizon):
            candidates = np.flatnonzero(earliest <= k)
            if len(candidates) > total:
                v = suffix[candidates, k]
                cutoff = np.partition(v, len(v) - total)[len(v) - total]
                candidates = candidates[v >= cutoff]
                candidates = candidates[np.lexsort((ties[rows[candidates]], -suffix[candidates, k]))[:total]]
            shortlist.append(candidates)
        devices = np.unique(np.concatenate(shortlist))
        devices = devices[np.argsort(ties[rows[devices]], kind="stable")]
        dummy = total - current
        cols = len(devices) + dummy
        if total * cols > max_cells:
            return {"status": "incomplete", "issued": None, "issued_by_day": None,
                    "planned_value_by_day": None}
        cost = np.full((total, cols), np.inf, dtype=np.float64)
        start = 0
        for k, size in enumerate(sizes):
            end = start + size
            valid = earliest[devices] <= k
            cost[start:end, :len(devices)] = np.where(valid, -suffix[devices, k], np.inf)
            if k:
                cost[start:end, len(devices):] = 0.0
            start = end
        # Sorting physical identities beforehand makes tied solutions
        # independent of input row order. There is no epsilon perturbation.
        rr, cc = linear_sum_assignment(cost)
        if len(rr) != total or not np.isfinite(cost[rr, cc]).all():
            raise AssertionError("infeasible bounded assignment")
        planned[t] = -float(np.sum(cost[rr, cc]))
        chosen = cc[rr < current]
        if len(chosen) != current or np.any(chosen >= len(devices)):
            raise AssertionError("failed mandatory current issue count")
        taken = rows[devices[chosen]]
        # Same-day ledger order is canonical, not a new scoring feature.
        taken = taken[np.argsort(ties[taken], kind="stable")]
        last[inverse[taken]] = t
        issued.extend(taken.tolist())
    at = np.asarray(issued, dtype=np.int64)
    return {"status": "complete", "issued": at,
            "issued_by_day": np.bincount(day[at], minlength=len(slots)),
            "planned_value_by_day": planned}
