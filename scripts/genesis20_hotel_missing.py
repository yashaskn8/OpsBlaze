"""Full-input completion bounds for the frozen anonymous Hotel pressure ranker.

This is offline evidence assurance, not a production detector. A partial
observation can recover a conclusion only if it holds under every completion
of missing measurements within this frozen finite-channel scoring model.
It is not a proof of victim harm or source-label correctness.
The admissible completion domain is finite IEEE-754 samples with magnitude <=1e100.
"""

from __future__ import annotations

import warnings

import numpy as np
from scripts.genesis20_hotel_pressure import COST, FEATURES


def rank_bounds(a):
    """All-peer signed-rank intervals with conservative ties.

    For an observed value, unknown peers can each contribute -1, 0 or 1.
    For an unobserved value, the full possible signed rank range is [-1,1].
    """
    a = np.asarray(a, dtype=float)
    if a.ndim != 2 or not 4 <= a.shape[0] <= 256:
        raise ValueError("invalid bounded peer matrix")
    present = np.isfinite(a)
    left, right = a[:, None], a[None, :]
    visible = present[:, None] & present[None, :]
    net = ((left > right) & visible).sum(axis=1) - ((left < right) & visible).sum(
        axis=1
    )
    unknown = a.shape[0] - present.sum(axis=0)
    lower = np.where(present, (net - unknown) / (a.shape[0] - 1), -1.0)
    upper = np.where(present, (net + unknown) / (a.shape[0] - 1), 1.0)
    return lower, upper


def transformed_complete(ref, current):
    """Invalidate dependent channels conservatively before computing ranks.

    The population normalization floor depends on all reference rows. Missing
    ANY calibration point for a column makes that entire column unknown across
    peers. An incomplete current row makes its affected feature unknown; per-work
    features additionally require a complete instructions channel.
    """
    ref, current = np.asarray(ref, dtype=float), np.asarray(current, dtype=float)
    if (
        ref.ndim != 3
        or current.ndim != 3
        or ref.shape[:2] != current.shape[:2]
        or ref.shape[1] != len(FEATURES)
        or not 4 <= ref.shape[0] <= 256
        or not 3 <= ref.shape[2] <= 4096
        or not 3 <= current.shape[2] <= 4096
    ):
        raise ValueError("service x 20-counter x time required")
    if np.any(np.abs(ref[np.isfinite(ref)]) > 1e100) or np.any(
        np.abs(current[np.isfinite(current)]) > 1e100
    ):
        raise ValueError("outside bounded numerical domain")
    base_complete = np.isfinite(ref).all(axis=(0, 2))
    current_complete = np.isfinite(current).all(axis=2)
    ref = np.where(np.isfinite(ref), ref, np.nan)
    current = np.where(np.isfinite(current), current, np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        a = np.nanquantile(ref, [0.2, 0.5, 0.8], axis=2)
        b = np.nanquantile(current, [0.2, 0.5, 0.8], axis=2)
        mid = np.abs(a[1])
        unit = np.maximum(np.maximum(mid, 0.03 * np.nanmedian(mid, axis=0)), 1e-8)
        delta = np.arcsinh(b / unit) - np.arcsinh(a / unit)
        delta = np.where(
            base_complete[None, None, :] & current_complete[None, :, :], delta, np.nan
        )
        delta[:, :, list(COST)] -= delta[:, :, [17]]
        center = delta[1].copy()
        tail = delta[2] - delta[0]
        center[:, 0] *= -1
        return np.column_stack((center, tail, np.abs(center)))


def score_bounds(ref, current, weights):
    """Linear envelope on the complete-input scoring vector, with roundoff pad."""
    w = np.asarray(weights, dtype=float)
    if (
        w.shape != (3 * len(FEATURES),)
        or not np.isfinite(w).all()
        or np.max(np.abs(w)) > 1e6
    ):
        raise ValueError("invalid frozen model")
    a, b = rank_bounds(transformed_complete(ref, current))
    p = np.maximum(w, 0)
    n = np.minimum(w, 0)
    margin = 1e-12 * (1 + np.sum(np.abs(w)))
    return a @ p + b @ n - margin, b @ p + a @ n + margin


def certify(ref, current, weights, threshold):
    """Return invariants of hypothetical fully observed predictions, or abstain.

    top1=None is unresolved, never a healthy or null decision. selected=None
    means exact selection cannot be supported. A resolved empty tuple is a
    complete-input selection invariant; not proof that there is no failure.
    """
    if not np.isfinite(threshold):
        raise ValueError("invalid frozen threshold")
    lower, upper = score_bounds(ref, current, weights)
    top = [i for i in range(len(lower)) if lower[i] > np.delete(upper, i).max()]
    must = lower > threshold
    may = upper > threshold
    # The frozen select() suppresses essentially constant vectors; ensure an
    # invariant nonempty answer also excludes that case.
    separation = lower.max() - upper.min() > 1e-12
    if not may.any():
        selected = ()
    elif np.array_equal(must, may) and separation:
        selected = tuple(np.flatnonzero(must).tolist())
    else:
        selected = None
    return {
        "top1": top[0] if top else None,
        "selected": selected,
        "lower": lower,
        "upper": upper,
        "midpoint": (lower + upper) * 0.5,
    }
