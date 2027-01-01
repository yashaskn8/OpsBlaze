"""Opt-in research boundary around the frozen three-day warning experiment.

Input masks represent score admissibility, not physical fault absence. The
caller still owes provenance, causal feature construction and sensor quality
adjudication. This wrapper does not make the model safe to deploy.
"""

from __future__ import annotations

import numpy as np
from scripts.genesis20_warning_queue import assess, queue

MAX_ORIGINS = 8_000_000
MAX_DAYS = 366


def _integers(value):
    a = np.asarray(value)
    if a.ndim != 1 or a.dtype.kind not in "iu":
        raise ValueError("expected one-dimensional integer input")
    return a


def _calendar(ids, day, slots, horizon):
    ids, day, slots = map(_integers, (ids, day, slots))
    if (
        isinstance(horizon, (bool, np.bool_))
        or not isinstance(horizon, (int, np.integer))
        or not 1 <= horizon <= 3
        or not 1 <= len(slots) <= MAX_DAYS
        or len(ids) > MAX_ORIGINS
        or len(ids) != len(day)
        or np.any(ids < 0)
        or np.any(day < 0)
        or np.any(day >= len(slots))
        or np.any(slots < 0)
        or np.any(slots > MAX_ORIGINS)
    ):
        raise ValueError("invalid bounded warning calendar")
    # Compact caller IDs independently of their magnitude before checking duplicates.
    _, inverse = np.unique(ids, return_inverse=True)
    day = day.astype(np.int64)
    if len(np.unique(inverse * len(slots) + day)) != len(ids):
        raise ValueError("duplicate device epoch/calendar day")
    return ids, day, slots.astype(np.int64)


def _scores(value, mask, n):
    v = np.asarray(value)
    if v.shape != (n,) or v.dtype.kind not in "fiu":
        raise ValueError("invalid ranking score shape or type")
    available = np.ones(n, bool) if mask is None else np.asarray(mask)
    if available.shape != (n,) or available.dtype.kind != "b":
        raise ValueError("availability must be an explicit boolean per score")
    # Float conversion avoids unsigned negation wrap in descending-sort keys.
    # Reject precision-losing integer rankings and extended floating types.
    if v.dtype.kind in "iu" and (
        np.any(v > 2**53) or (v.dtype.kind == "i" and np.any(v < -(2**53)))
    ):
        raise ValueError("integer score outside binary64 exact range")
    if v.dtype.kind == "f" and v.dtype.itemsize > 8:
        raise ValueError("ranking format exceeds binary64")
    v = v.astype(np.float64)
    if not np.isfinite(v[available]).all():
        raise ValueError("nonfinite admitted score")
    return np.where(available, v, 0.0), available


def guarded_dispatch(
    ids,
    day,
    ties,
    risk,
    change,
    slots,
    *,
    horizon=3,
    change_share=False,
    risk_available=None,
    change_available=None,
):
    """Conservative issue admission. Missing risk costs an opportunity, not a fake warning.

    An unavailable growth score cannot win a reserved growth slot. It may
    backfill using an available risk score. Unfilled capacity is reported.
    """
    ids, day, slots = _calendar(ids, day, slots, horizon)
    n = len(ids)
    ties = _integers(ties)
    if len(ties) != n:
        raise ValueError("tie key count differs")
    # Check time consistency and simultaneous uniqueness of stable identities:
    # a key may recur across different model epochs, but never twice on a day.
    _, tk = np.unique(ties, return_inverse=True)
    if len(np.unique(tk * len(slots) + day)) != n:
        raise ValueError("colliding same-day tie key")
    seq = np.argsort(ids, kind="stable")
    if np.any((ids[seq][1:] == ids[seq][:-1]) & (ties[seq][1:] != ties[seq][:-1])):
        raise ValueError("unstable tie key within device epoch")
    risk, valid = _scores(risk, risk_available, n)
    change, change_valid = _scores(change, change_available, n)
    selected = np.flatnonzero(valid)
    local = queue(
        ids[selected],
        day[selected],
        ties[selected],
        risk[selected],
        change[selected],
        slots,
        horizon=horizon,
        change_share=change_share,
    )
    issues = selected[local]
    actual = np.bincount(day[issues], minlength=len(slots))
    return {
        "issued": issues,
        "issued_by_day": actual,
        "unfilled_by_day": slots - actual,
        "unavailable_risk_by_day": np.bincount(day[~valid], minlength=len(slots)),
        "unavailable_change_by_day": np.bincount(
            day[~change_valid], minlength=len(slots)
        ),
    }


def guarded_assess(ids, day, issued, target, lead, events, slots, *, horizon=3):
    """Reject inconsistent proof inputs before counting an issued warning.

    A healthy/unknown origin cannot have a positive lead. Positive origins for
    one epoch must name the same failure day. Budget and cooldown are checked
    independently of dispatch. This does not authenticate external labels.
    """
    ids, day, slots = _calendar(ids, day, slots, horizon)
    issued, target, lead, events = map(_integers, (issued, target, lead, events))
    if (
        len(target) != len(ids)
        or len(lead) != len(ids)
        or len(np.unique(events)) != len(events)
        or np.any(events < 0)
        or np.any(issued < 0)
        or np.any(issued >= len(ids))
        or len(np.unique(issued)) != len(issued)
        or not np.isin(target, [-1, 0, 1]).all()
    ):
        raise ValueError("malformed warning evidence")
    positive = target == 1
    if (
        np.any(lead[~positive] != 0)
        or np.any(lead[positive] < 1)
        or np.any(lead[positive] > horizon)
        or not np.isin(ids[positive], events).all()
    ):
        raise ValueError("unsupported positive warning evidence")
    pids = ids[positive]
    event_day = day[positive] + lead[positive].astype(np.int64)
    order = np.argsort(pids, kind="stable")
    if np.any(
        (pids[order][1:] == pids[order][:-1])
        & (event_day[order][1:] != event_day[order][:-1])
    ):
        raise ValueError("inconsistent event clock")
    if np.any(event_day >= len(slots)):
        raise ValueError("positive event lies outside observed calendar")
    unique_events, first = np.unique(pids, return_index=True)
    if len(unique_events):
        at = np.minimum(np.searchsorted(unique_events, ids), len(unique_events) - 1)
        bound = unique_events[at] == ids
        delta = event_day[first][at] - day
        if np.any(
            bound
            & (
                (delta <= 0)
                | ((delta <= horizon) & ~positive)
                | ((delta > horizon) & positive)
            )
        ):
            raise ValueError("origin labels contradict a known failure clock")
    if np.any(np.bincount(day[issued], minlength=len(slots)) > slots):
        raise ValueError("daily issue budget exceeded")
    chronology = issued[np.lexsort((day[issued], ids[issued]))]
    if np.any(
        (ids[chronology][1:] == ids[chronology][:-1])
        & (np.diff(day[chronology]) < horizon)
    ):
        raise ValueError("warning issued before earlier expiry")
    # Earliest in-window issue is credited even if ledgers arrive unsorted.
    issued = issued[np.argsort(day[issued], kind="stable")]
    return assess(ids, issued, target, lead, events)
