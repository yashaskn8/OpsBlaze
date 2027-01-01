"""Scope-bounded export calibration, using independently supplied raw telemetry.

Checks an externally documented recurrence, not arbitrary causal structure.
No result certifies a causal link or proves the attestation is genuine.
"""

from dataclasses import dataclass
import numpy as np

from scripts.genesis18_innovation import innovations
from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)


@dataclass(frozen=True)
class TransferEvidence:
    channel: int
    pole: float
    observed_pairs: tuple
    max_residual: float
    used_raw_observations: int


@dataclass(frozen=True)
class PairedResult:
    state: str
    reason: str
    edge_lags: frozenset
    transfers: tuple = ()


def _clock(stamps, n, period, anchor):
    vals = (
        anchor + period * np.arange(n)
        if stamps is None
        else np.asarray(stamps, dtype=float)
    )
    if vals.shape != (n,) or not np.isfinite(vals).all() or (np.diff(vals) <= 0).any():
        raise ValueError("invalid_or_duplicate_clock")
    grid = (vals - anchor) / period
    if not np.isfinite(grid).all() or np.max(np.abs(grid), initial=0) > 1e12:
        raise ValueError("clock_out_of_range")
    ticks = np.rint(grid)
    if np.max(np.abs(grid - ticks), initial=0) > 1e-7 or (np.diff(ticks) <= 0).any():
        raise ValueError("clock_not_on_declared_grid")
    return ticks.astype(np.int64)


def _aligned(raw, times_raw, times_export):
    """One exact time-key match. No duplicate-key merge or interpolation."""
    pos = np.searchsorted(times_raw, times_export)
    ok = pos < len(raw)
    idx = np.flatnonzero(ok)
    idx = idx[times_raw[pos[idx]] == times_export[idx]]
    out = np.full(len(times_export), np.nan)
    out[idx] = raw[pos[idx]]
    return out


def _transfer(y, raw, previous, channel, absolute_error_bound):
    # For a declared normalized first-order recorder:
    # exported(t)-raw(t) = phi (exported(t-1)-raw(t)).
    # Fit once in the first chronological half and compare across each quarter.
    finite = np.isfinite(y) & np.isfinite(raw) & np.isfinite(previous)
    count = tuple(int(finite[z].sum()) for z in np.array_split(np.arange(len(y)), 4))
    blocks = np.array_split(np.arange(len(y)), 4)
    if any(m < max(16, len(z) // 3) for m, z in zip(count, blocks, strict=True)):
        return None, "insufficient_time_matched_pairs"
    # Interval feasibility gives an independently replayable algebraic check.
    # Normalize per row, so one huge outlier cannot set another row's tolerance.
    scale = np.maximum.reduce([np.abs(y), np.abs(raw), np.abs(previous)])
    scale = np.where(scale > 0, scale, 1.0)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        a = previous / scale - raw / scale
        b = y / scale - raw / scale
        budget = 2 * (absolute_error_bound / scale + 1.0e-9)

    def feasible(mask):
        aa, bb, eps = a[mask], b[mask], budget[mask]
        inform = np.abs(aa) > 1.0e-14
        if np.any(np.abs(bb[~inform]) > eps[~inform]):
            return None
        if not inform.any():
            return None
        with np.errstate(divide="ignore", over="ignore"):
            low = (bb[inform] - eps[inform]) / aa[inform]
            high = (bb[inform] + eps[inform]) / aa[inform]
        lo = max(0.0, float(np.max(np.minimum(low, high))))
        hi = min(float(np.nextafter(1.0, 0.0)), float(np.min(np.maximum(low, high))))
        return None if hi < lo else (lo, hi)

    train = finite.copy()
    train[blocks[2][0] :] = False
    first = feasible(train)
    if first is None:
        return None, "contradictory_or_unexcited_training"
    if first[1] - first[0] > 0.08:
        return None, "weak_transfer_identification"
    phi = 0.0 if first[0] == 0.0 else float((first[0] + first[1]) / 2)
    # Every chronological block must be both independently constraining and
    # consistent with the pole selected *before* viewing validation blocks.
    for idx in blocks:
        mask = np.zeros(len(y), dtype=bool)
        mask[idx] = True
        window = feasible(finite & mask)
        if window is None:
            return None, "contradictory_or_nonstationary_transfer"
        if window[1] - window[0] > 0.08:
            return None, "locally_unexcited_calibration"
    err = np.abs(b[finite] - phi * a[finite])
    if np.any(~np.isfinite(err)) or np.any(err > budget[finite] + 1.0e-14):
        return None, "contradictory_or_nonstationary_transfer"
    # Identity does not require a previous observation; check every same-tick pair.
    if phi == 0.0:
        both = np.isfinite(y) & np.isfinite(raw)
        factor = np.maximum(np.maximum(np.abs(y[both]), np.abs(raw[both])), 1e-300)
        with np.errstate(over="ignore"):
            if np.any(
                np.abs(y[both] / factor - raw[both] / factor)
                > 2 * (absolute_error_bound / factor + 1.0e-9)
            ):
                return None, "contradictory_identity"
    return TransferEvidence(
        channel,
        phi,
        count,
        float(np.max(err * scale[finite])),
        int(np.isfinite(raw).sum()),
    ), "mapped_and_replayed"


def paired_evidence(
    x,
    raw,
    channel,
    timestamps=None,
    raw_timestamps=None,
    *,
    sample_period=1.0,
    evidence_verified=False,
    absolute_error_bound=0.0,
    order=6,
):
    """Verify only the supplied same-unit export recurrence on observed pairs.

    evidence_verified is a caller eligibility declaration that raw measurements
    share sensor identity, units, independently calibrated clock and stable
    pre-export provenance. It does not authenticate metadata. Raw must not be
    reconstructed from the export being tested. Multiple explicitly paired
    columns are supported atomically. The numerical profile requires enough
    observations in all chronological quarters; informative missingness or
    an unobserved change point cannot be disproved by passing this check.
    """
    x = np.asarray(x, dtype=float)
    if (
        x.ndim != 2
        or not 2 <= x.shape[1] <= 16
        or not 64 <= len(x) <= 20000
        or not isinstance(order, (int, np.integer))
        or not 1 <= order <= 12
    ):
        return PairedResult("outside_scope", "invalid_table_or_order", frozenset())
    if (
        not np.isfinite(sample_period)
        or sample_period <= 0
        or not np.isfinite(absolute_error_bound)
        or absolute_error_bound < 0
    ):
        return PairedResult(
            "outside_scope", "invalid_clock_or_error_budget", frozenset()
        )
    stamp = (
        np.arange(len(x)) * sample_period
        if timestamps is None
        else np.asarray(timestamps, dtype=float)
    )
    if stamp.shape != (len(x),) or not np.isfinite(stamp).all():
        return PairedResult("outside_scope", "invalid_clock", frozenset())
    anchor = stamp[0]
    try:
        ticks = _clock(stamp, len(x), sample_period, anchor)
    except ValueError as exc:
        return PairedResult("outside_scope", str(exc), frozenset())
    baseline = matched_hypotheses(x, order, timestamps=ticks, sample_period=1.0)

    def decline(reason):
        return PairedResult(
            "ambiguous_no_admissible_profile", reason, baseline.edge_lags
        )

    if evidence_verified is not True:
        return PairedResult(
            "outside_scope", "paired_calibration_not_established", baseline.edge_lags
        )
    channels = (
        (int(channel),)
        if isinstance(channel, (int, np.integer)) and not isinstance(channel, bool)
        else channel
    )
    if (
        not isinstance(channels, (list, tuple))
        or not channels
        or not all(
            isinstance(c, (int, np.integer))
            and not isinstance(c, bool)
            and 0 <= c < x.shape[1]
            for c in channels
        )
        or len(set(channels)) != len(channels)
    ):
        return decline("invalid_paired_channel")
    try:
        raw = np.asarray(raw, dtype=float)
    except (ValueError, TypeError):
        return decline("invalid_raw_values")
    if raw.ndim == 1:
        raw = raw[:, None]
    if raw.ndim != 2 or not 1 <= len(raw) <= 20000 or raw.shape[1] != len(channels):
        return decline("invalid_raw_shape")
    if raw_timestamps is None:
        if len(raw) != len(ticks):
            return decline("raw_clock_not_established")
        rticks = ticks
    else:
        try:
            rticks = _clock(raw_timestamps, len(raw), sample_period, anchor)
        except ValueError as exc:
            return decline(str(exc))
    prev = _lag_views(x, ticks, 1.0, 1)[1]
    resolved = x.copy()
    receipts = []
    for i, j in enumerate(channels):
        values = _aligned(raw[:, i], rticks, ticks)
        receipt, reason = _transfer(
            x[:, j], values, prev[:, j], int(j), absolute_error_bound
        )
        if receipt is None:
            return decline(reason)
        receipts.append(receipt)
        # Replace only with an independently supplied observed raw sample.
        # In a missing raw interval, keep it missing; never infer from y.
        resolved[:, j] = values
    if np.all(np.diff(ticks) == 1):
        graph = frozenset(innovations(resolved, order))
    else:
        graph = _clock_innovations(_lag_views(resolved, ticks, 1.0, order + 1), order)
    return PairedResult(
        "verified_transfer_profile_only",
        "observed_recurrence_only_not_causal",
        graph,
        tuple(receipts),
    )
