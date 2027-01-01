"""Evidence hierarchy for offline temporal hypotheses, never causal certificates."""

from dataclasses import dataclass
import numpy as np

from scripts.genesis18_innovation import innovations
from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)
from scripts.genesis20_temporal_joint import _loss
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_paired import _aligned, _clock, paired_evidence


@dataclass(frozen=True)
class Prepared:
    state: str
    reason: str
    values: np.ndarray
    ticks: np.ndarray
    paired_channels: tuple
    measured_counts: tuple
    derived_counts: tuple
    edge_lags: frozenset


@dataclass(frozen=True)
class Hierarchy:
    state: str
    reason: str
    edge_lags: frozenset
    paired_channels: tuple = ()
    measured_counts: tuple = ()
    derived_counts: tuple = ()
    competing_edge_lags: tuple = ()
    changed_targets: tuple = ()


def _observed_graph(x, ticks, order):
    if np.all(np.diff(ticks) == 1):
        return frozenset(innovations(x, order))
    return _clock_innovations(_lag_views(x, ticks, 1.0, order + 1), order)


def prepare_paired(
    x,
    raw=None,
    channel=None,
    timestamps=None,
    raw_timestamps=None,
    *,
    sample_period=1.0,
    evidence_verified=False,
    declared_poles=None,
    recurrence_verified=False,
    order=6,
):
    """Raw samples take precedence. Derive gaps only under a pre-attested pole.

    evidence_verified is the acquisition/identity calibration contract for
    raw measurements. recurrence_verified independently covers the *entire*
    evaluated time range, with the exact normalized recurrence and supplied
    pole. Neither bool authenticates the contract. A fit alone cannot justify
    deriving samples in an otherwise unobserved region. A noisy recurrence
    requires a different interval estimator; this function assumes exact
    coefficients and an error-free arithmetic model up to numerical tolerance.
    """
    x = np.asarray(x, dtype=float)
    verified = paired_evidence(
        x,
        raw,
        channel,
        timestamps,
        raw_timestamps,
        sample_period=sample_period,
        evidence_verified=evidence_verified,
        order=order,
    )

    def observed():
        return Prepared(
            "observed_only",
            verified.reason,
            x.copy(),
            np.empty(0, dtype=int),
            (),
            (),
            (),
            verified.edge_lags,
        )

    if verified.state != "verified_transfer_profile_only":
        return observed()
    times = (
        np.arange(len(x)) * sample_period
        if timestamps is None
        else np.asarray(timestamps, dtype=float)
    )
    ticks = _clock(times, len(x), sample_period, times[0])
    raw = np.asarray(raw, dtype=float)
    if raw.ndim == 1:
        raw = raw[:, None]
    rticks = (
        ticks
        if raw_timestamps is None
        else _clock(raw_timestamps, len(raw), sample_period, times[0])
    )
    channels = tuple(t.channel for t in verified.transfers)
    resolved = x.copy()
    measured = []
    for i, j in enumerate(channels):
        resolved[:, j] = _aligned(raw[:, i], rticks, ticks)
        measured.append(int(np.isfinite(resolved[:, j]).sum()))

    def only(reason):
        return Prepared(
            "calibrated_raw_only",
            reason,
            resolved,
            ticks,
            channels,
            tuple(measured),
            tuple(0 for _ in channels),
            verified.edge_lags,
        )

    if recurrence_verified is not True:
        return only("stable_recurrence_not_independently_established")
    if declared_poles is None:
        return only("declared_poles_missing")
    try:
        poles = np.atleast_1d(np.asarray(declared_poles, dtype=float))
    except (TypeError, ValueError):
        return only("invalid_declared_poles")
    # The inverse amplifies error by at least 1/(1-phi). This exact arithmetic
    # interface excludes near-unit poles rather than masking that instability.
    if (
        poles.shape != (len(channels),)
        or not np.isfinite(poles).all()
        or np.any(poles < 0.0)
        or np.any(poles > 0.95)
    ):
        return only("unstable_or_unqualified_declared_pole")
    prior = _lag_views(x, ticks, 1.0, 1)[1]
    inferred = resolved.copy()
    counts = []
    for j, phi in zip(channels, poles, strict=True):
        cur = x[:, j]
        prev = prior[:, j]
        actual = resolved[:, j]
        if phi == 0:
            calc = cur.copy()
            available = np.isfinite(cur)
        else:
            scale = np.maximum(np.maximum(np.abs(cur), np.abs(prev)), 1.0e-300)
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                calc = ((cur / scale - phi * prev / scale) / (1 - phi)) * scale
            available = np.isfinite(cur) & np.isfinite(prev) & np.isfinite(calc)
        compare = available & np.isfinite(actual)
        # Corroborate the exact independently declared inverse against every
        # available *measured* paired sample. No fitted pole is used for
        # missing raw values. A contradictory channel blocks all derivations.
        magnitude = np.maximum(
            np.maximum(np.abs(cur[compare]), np.abs(actual[compare])), 1.0e-300
        )
        if phi:
            magnitude = np.maximum(magnitude, np.abs(prev[compare]))
            delta = (
                cur[compare] / magnitude
                - phi * prev[compare] / magnitude
                - (1 - phi) * actual[compare] / magnitude
            )
        else:
            delta = cur[compare] / magnitude - actual[compare] / magnitude
        if (
            not compare.any()
            or np.any(~np.isfinite(delta))
            or np.any(np.abs(delta) > 2.0e-9)
        ):
            return only("declared_inverse_contradicts_observed_raw")
        replace = available & ~np.isfinite(actual)
        inferred[replace, j] = calc[replace]
        counts.append(int(replace.sum()))
    return Prepared(
        "conditional_export_inverse",
        "derived_only_under_external_stable_recurrence",
        inferred,
        ticks,
        channels,
        tuple(measured),
        tuple(counts),
        _observed_graph(inferred, ticks, order),
    )


def _contest(h, target, options, order):
    # A and dense supports propose alternatives; D's joint physical + AR
    # disturbance loss checks support transfer on raw-coordinate observations.
    # No model is allowed to put an inferred export filter back on a known
    # raw channel. This comparison introduces *no* extra recorder pole.
    n = len(h[0])
    d = h[0].shape[1]
    rows = np.arange(n)
    pairs = sorted({(u, k) for g in options for u, _, k in g})
    ok = np.isfinite(np.column_stack([h[k][:, target] for k in range(3)])).all(axis=1)
    for u, k in pairs:
        ok &= np.isfinite(h[k][:, u]) & np.isfinite(h[k + 1][:, u])
    m = int(ok.sum())
    if m < max(96, 10 * (len(pairs) + 2)):
        return options[0], ()
    costs = {}
    sections = np.array_split(rows, 3)
    for g in options:
        cols = sorted((u, k) for u, _, k in g)
        a = np.column_stack(
            [h[0][:, target], h[1][:, target], *[h[k][:, u] for u, k in cols]]
        )
        b = np.column_stack(
            [h[1][:, target], h[2][:, target], *[h[k + 1][:, u] for u, k in cols]]
        )
        loss = []
        for ix in sections:
            test = ok & (rows >= ix[0]) & (rows <= ix[-1])
            train = ok & ((rows < ix[0] - order - 2) | (rows > ix[-1] + order + 2))
            nt = int(test.sum())
            if nt < 20 or train.sum() < max(48, 5 * (len(cols) + 1)):
                return options[0], ()
            fit = _loss(a, b, train, test)
            if fit is None:
                return options[0], ()
            rss, p = fit
            loss.append(
                nt * np.log(max(rss / nt, 1.0e-16))
                + (
                    (len(cols) + p) * np.log(m)
                    + 2 * len(cols) * np.log(max(2, (d - 1) * order))
                )
                / 3
            )
        costs[g] = np.asarray(loss)
    base = options[0]
    stronger = [
        g
        for g in options[1:]
        if np.all(costs[g] < costs[base])
        and float(sum(costs[base] - costs[g])) > np.log(len(options))
    ]
    if not stronger:
        return base, ()
    best = min(stronger, key=lambda g: float(sum(costs[g])))
    return best, (target, m, tuple(map(float, costs[base] - costs[best])))


def hierarchical_hypotheses(
    x,
    raw=None,
    channel=None,
    timestamps=None,
    raw_timestamps=None,
    *,
    sample_period=1.0,
    evidence_verified=False,
    declared_poles=None,
    recurrence_verified=False,
    order=6,
):
    prepared = prepare_paired(
        x,
        raw,
        channel,
        timestamps,
        raw_timestamps,
        sample_period=sample_period,
        evidence_verified=evidence_verified,
        declared_poles=declared_poles,
        recurrence_verified=recurrence_verified,
        order=order,
    )
    base = prepared.edge_lags
    if prepared.state == "observed_only":
        return Hierarchy(prepared.state, prepared.reason, base)
    h = _lag_views(prepared.values, prepared.ticks, 1.0, order + 2)
    a = matched_hypotheses(prepared.values, order, timestamps=prepared.ticks).edge_lags
    changed = []
    result = set(base)
    for v in range(prepared.values.shape[1]):
        incumbent = frozenset(e for e in base if e[1] == v)
        gap = frozenset(e for e in a if e[1] == v)
        dense = _dense(h, order, v)
        options = [incumbent, gap]
        if dense is not None:
            g, channels, _ = dense
            # Never erase an incumbent edge merely because its source was
            # omitted by the local dense fit.
            anchored = g | frozenset(e for e in incumbent if e[0] not in channels)
            options.append(anchored)
            options.append(anchored | gap)
        options = list(dict.fromkeys(options))
        if len(options) == 1:
            continue
        best, note = _contest(h, v, options, order)
        if note:
            result.difference_update(incumbent)
            result.update(best)
            changed.append(note)
    return Hierarchy(
        prepared.state,
        prepared.reason,
        frozenset(result),
        prepared.paired_channels,
        prepared.measured_counts,
        prepared.derived_counts,
        tuple(dict.fromkeys([base, a])),
        tuple(changed),
    )
