"""Training-only prospective survival partition; no runtime activation.

A period must use an absolute calendar ordinal, not panel-local day indexes.
The validated source risk-set builder must supply the complete observed
conditional period population. Positive means a dated event at origin+offset.
The partition does not prove those source labels; it prevents a fitting
period and a validation period from referring to the same future dated event.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import numpy as np

_MAX_ORDINAL = date.max.toordinal()


@dataclass(frozen=True)
class ForwardRiskSplit:
    train: np.ndarray
    validation: np.ndarray
    purged: np.ndarray
    latest_fit_outcome: int
    earliest_validation_origin: int


def _integer_vector(value, name, minimum, maximum):
    a = np.asarray(value)
    if a.ndim != 1 or a.dtype.kind not in "iu" or not a.size:
        raise ValueError(f"invalid {name}")
    # Bounds are checked before narrowing to avoid unsigned wrap.
    if a.min() < minimum or a.max() > maximum:
        raise ValueError(f"invalid {name} range")
    return a.astype(np.int64, copy=False)


def forward_risk_split(origin_ordinal, hazard_offset, labels, cutoff_ordinal, *, max_horizon=3):
    """Place only completed prior risk periods into fitting; purge straddlers.

    A training period's *outcome day* must precede cutoff, while validation's
    *origin* is on/after cutoff. Each row goes to exactly one partition. Both
    partitions must contain positive and negative periods for binary fitting
    and assessment; this is not sufficient to prove external qualification.
    No labels decide cutoff or put rows across the temporal boundary.
    """
    if type(max_horizon) is not int or not 1 <= max_horizon <= 365:
        raise ValueError("invalid horizon")
    if type(cutoff_ordinal) is not int or not 1 <= cutoff_ordinal <= _MAX_ORDINAL:
        raise ValueError("invalid cutoff ordinal")
    origin = _integer_vector(origin_ordinal, "origin", 1, _MAX_ORDINAL)
    offset = _integer_vector(hazard_offset, "offset", 1, max_horizon)
    y = _integer_vector(labels, "labels", 0, 1)
    if len(origin) != len(offset) or len(origin) != len(y):
        raise ValueError("unaligned periods")
    outcome = origin + offset
    if outcome.max() > _MAX_ORDINAL:
        raise ValueError("unrepresentable outcome date")
    train = np.flatnonzero(outcome < cutoff_ordinal)
    validation = np.flatnonzero(origin >= cutoff_ordinal)
    purged = np.flatnonzero((origin < cutoff_ordinal) & (outcome >= cutoff_ordinal))
    for part, name in ((train, "train"), (validation, "validation")):
        if not len(part) or not np.any(y[part] == 0) or not np.any(y[part] == 1):
            raise ValueError(f"{name} must contain both observed classes")
    latest, earliest = int(outcome[train].max()), int(origin[validation].min())
    if not latest < cutoff_ordinal <= earliest or len(train)+len(validation)+len(purged) != len(y):
        raise AssertionError("chronological partition invariant")
    for part in (train, validation, purged):
        part.flags.writeable = False
    return ForwardRiskSplit(train, validation, purged, latest, earliest)
