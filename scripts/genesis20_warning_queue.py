"""Offline H-day warning queues. Dispatch uses scores, device identity and past issues only."""

from __future__ import annotations

import numpy as np


def queue(ids, day, ties, risk, change, slots, *, horizon=3, change_share=False):
    """Slots are known at issue time; never pass outcomes. Returns chronological row indices.

    Devices can be re-alerted only when a prior horizon expires. With the
    challenger, one in four daily slots is reserved for an observed positive
    change. Unused change slots return to risk ranking. Ties use stable device
    keys supplied by the caller; neither input file order nor labels break ties.
    """
    ids, day, ties, risk, change = map(np.asarray, (ids, day, ties, risk, change))
    if (
        len({v.shape for v in (ids, day, ties, risk, change)}) != 1
        or ids.ndim != 1
        or ids.dtype.kind not in "iu"
        or day.dtype.kind not in "iu"
        or horizon < 1
        or np.any(ids < 0)
        or np.any(day < 0)
        or np.any(day >= len(slots))
        or any(int(k) != k or k < 0 for k in slots)
        or not np.isfinite(risk).all()
        or not np.isfinite(change).all()
    ):
        raise ValueError("invalid dispatch input")
    if not len(ids):
        return np.array([], dtype=np.int64)
    # Compact caller IDs first so a large, sparse input ID cannot dictate allocation.
    _, ids = np.unique(ids, return_inverse=True)
    epoch_days = ids.astype(np.int64) * len(slots) + day.astype(np.int64)
    if len(np.unique(epoch_days)) != len(ids):
        raise ValueError("multiple origins for one device on an issue date")
    issued = []
    last = np.full(int(ids.max()) + 1, -horizon, dtype=np.int32)
    for t, budget in enumerate(slots):
        if not budget:
            continue
        eligible = np.flatnonzero((day == t) & (t - last[ids] >= horizon))
        if not len(eligible):
            continue

        # Restrict sort to the high tail, retaining all cutoff ties.
        def top(rows, key, n):
            if n <= 0 or len(rows) == 0:
                return rows[:0]
            if len(rows) > n:
                v = key[rows]
                cutoff = np.partition(v, len(v) - n)[len(v) - n]
                rows = rows[v >= cutoff]
            values = key[rows]
            # Negation wraps for unsigned values and the signed minimum.
            # Integer bitwise complement reverses the exact integer ordering
            # without overflow or conversion to an imprecise float.
            descending = np.bitwise_not(values) if values.dtype.kind in "iu" else -values
            return rows[np.lexsort((ties[rows], descending))[:n]]

        spare = int(budget) // 4 if change_share else 0
        core = top(eligible, risk, int(budget) - spare)
        remainder = (
            np.setdiff1d(eligible, core, assume_unique=True) if spare else eligible[:0]
        )
        changed = top(remainder[change[remainder] > 0], change, spare)
        short = int(budget) - len(core) - len(changed)
        back = (
            top(np.setdiff1d(remainder, changed, assume_unique=True), risk, short)
            if short
            else changed[:0]
        )
        at = np.concatenate((core, changed, back))
        last[ids[at]] = t
        issued.extend(at)
    return np.asarray(issued, dtype=np.int64)


def assess(ids, issued, target, lead, events):
    """Score only after dispatch. All issued notifications, including censored, cost a slot."""
    ii = np.asarray(issued)
    positives = ii[target[ii] == 1]
    hits, first = np.unique(ids[positives], return_index=True)
    return {
        "issued": len(ii),
        "known_false": int(np.count_nonzero(target[ii] == 0)),
        "unresolved": int(np.count_nonzero(target[ii] < 0)),
        "unique_hits": len(hits),
        "duplicate_positive": int(len(positives) - len(hits)),
        "all_events": len(events),
        "unconditional_recall": float(len(hits) / len(events)) if len(events) else None,
        "precision_lower": float(len(hits) / len(ii)) if len(ii) else None,
        "lead_days": [
            int(np.count_nonzero(lead[positives[first]] == k)) for k in (1, 2, 3)
        ],
    }, np.isin(events, hits)
