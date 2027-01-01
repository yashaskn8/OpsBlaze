"""Exact, neutral SMART 188 token transitions, research-only.

Some vendors pack several measurements into the raw attribute. A change
or numerical ordering of the opaque integer token is not a timeout
count, physical damage measurement, or evidence of failure. Preserve
source integer precision before comparing consecutive prior observations.
Missingness and model/epoch gaps cut observation history.

The optional rounded arm intentionally reproduces float32 endpoint
comparison loss, with identical valid-pair masks, chronology and schema.
No labels or future rows enter these features.
"""

from dataclasses import dataclass

import numpy as np


EXACT188_NAMES = (
    "current_present",
    "current_nonzero_token",
    "lag1_pair_valid",
    "lag1_token_up",
    "lag1_token_down",
    "weighted_contiguous_exposure",
    "weighted_token_up_rate",
    "weighted_token_down_rate",
    "most_recent_change_interval",
    "any_recent_change",
)


@dataclass(frozen=True)
class Exact188History:
    """Validated source arrays. Caller maintains their immutability during scoring."""

    values: np.ndarray
    epoch: np.ndarray
    day: np.ndarray


def _integer_index(values, label):
    a = np.asarray(values)
    if a.ndim != 1 or a.dtype.kind not in "iu":
        raise ValueError(label + " must be a one-dimensional integer array")
    if a.size and (int(a.min()) < 0 or int(a.max()) > np.iinfo(np.int64).max):
        raise ValueError(label + " outside signed nonnegative integer range")
    return a.astype(np.int64, copy=False)


def _exact_values(values):
    a = np.asarray(values)
    # Reject floating inputs including float64: an integral-looking float
    # does not attest that its source was never rounded to float32.
    if a.ndim != 1 or a.dtype.kind != "i" or a.dtype.itemsize != 8:
        raise ValueError("exact signed int64 SMART source required")
    if a.size and int(a.min()) < -1:
        raise ValueError("only -1 is an admissible missing SMART sentinel")
    return a


def prepare_exact188(values, epoch, day):
    """Validate a complete immutable source once, before batched scoring."""
    a = _exact_values(values)
    e = _integer_index(epoch, "epoch")
    d = _integer_index(day, "day")
    if a.shape != e.shape or a.shape != d.shape:
        raise ValueError("incompatible SMART, epoch and calendar lengths")
    if np.any(e[1:] < e[:-1]) or np.any((e[1:] == e[:-1]) & (d[1:] <= d[:-1])):
        raise ValueError("ambiguous or unsorted epoch/calendar observations")
    return Exact188History(a, e, d)


def exact188_prepared(source, rows, *, rounded=False, window=7):
    """Ten neutral origin-time features; immutable validated source required.

    Numeric token up/down labels describe ordering of the opaque source
    encoding only, never increase/decrease in a physical timeout count.
    Most recent interval 1 means the pair ending at the origin; window+1
    is sentinel for no observed change. Exposure indicates how many
    history comparisons were actually available.
    """
    if not isinstance(source, Exact188History):
        raise TypeError("prepare_exact188 source required")
    if type(rounded) is not bool:
        raise ValueError("rounded comparison option must be boolean")
    if type(window) is not int or not 1 <= window <= 14:
        raise ValueError("window must be a bounded positive integer")
    r = _integer_index(rows, "rows")
    if len(r) and int(r.max()) >= len(source.values):
        raise ValueError("forecast origin outside source observations")
    v, epoch, day = source.values, source.epoch, source.day
    out = np.zeros((len(r), len(EXACT188_NAMES)), dtype=np.float32)
    present = v[r] >= 0
    out[:, 0] = present
    out[:, 1] = present & (v[r] != 0)
    out[:, 8] = window + 1
    alive = present.copy()
    exposure = np.zeros(len(r), np.float32)
    up_sum = np.zeros_like(exposure)
    down_sum = np.zeros_like(exposure)
    any_change = np.zeros(len(r), bool)

    for lag in range(1, window + 1):
        a, b = np.maximum(r - lag, 0), np.maximum(r - lag + 1, 0)
        continuous = (
            (r >= lag)
            & (epoch[a] == epoch[b])
            & ((day[b] - day[a]) == 1)
        )
        before, after = v[a], v[b]
        alive &= continuous & (before >= 0) & (after >= 0)
        if rounded:
            before = before.astype(np.float32)
            after = after.astype(np.float32)
        up = alive & (after > before)
        down = alive & (after < before)
        change = up | down
        if lag == 1:
            out[:, 2] = alive
            out[:, 3] = up
            out[:, 4] = down
        recent = change & ~any_change
        out[recent, 8] = lag
        any_change |= change
        weight = np.float32(2 ** (-(lag - 1) / 2))
        exposure += weight * alive
        up_sum += weight * up
        down_sum += weight * down
        # No reset inference from a decrease of a vendor-dependent packed
        # token: continue earlier observed comparisons unless a real gap.
    out[:, 5] = exposure
    np.divide(up_sum, exposure, out=out[:, 6], where=exposure > 0)
    np.divide(down_sum, exposure, out=out[:, 7], where=exposure > 0)
    out[:, 9] = any_change
    return out


def exact188(values, epoch, day, rows, *, rounded=False, window=7):
    """Convenience wrapper for small standalone evaluations and controls."""
    return exact188_prepared(
        prepare_exact188(values, epoch, day),
        rows,
        rounded=rounded,
        window=window,
    )


def neutral_words(values):
    """Return positional low/middle/high 16-bit words and validity mask.

    Research-only representation: does not establish vendor field meaning
    or order. Values outside the 48-bit range and missing observations are
    invalid, never decoded as zero measurements. Not used by exact188.
    """
    v = _exact_values(values)
    valid = (v >= 0) & (v <= (1 << 48) - 1)
    words = np.zeros((len(v), 3), dtype=np.uint16)
    for j, shift in enumerate((0, 16, 32)):
        words[valid, j] = ((v[valid] >> shift) & 0xFFFF).astype(np.uint16)
    return words, valid
