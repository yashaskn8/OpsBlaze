"""Calibrated rank and held-time model selection for temporal research.

Point hypotheses only. Neither observed predictive scores nor contract flags
authenticate a hidden graph or identify arbitrary causal effects.
"""

from dataclasses import dataclass
from math import log
import numpy as np

from scripts.genesis20_temporal_hierarchy import prepare_paired
from scripts.genesis20_temporal_paired import _aligned, _clock
from scripts.genesis29_temporal_joint_sparse import joint_sparse_hypotheses
from scripts.genesis30_temporal_adaptive_states import (
    joint_adaptive_hypotheses,
    _calibrate,
    _posterior,
    _mstep,
    _moments,
    _adapt,
    _edges,
)


@dataclass(frozen=True)
class ContractGraph:
    edge_lags: frozenset
    status: str
    fixed_hypothesis: frozenset = frozenset()
    adaptive_hypothesis: frozenset = frozenset()
    agreed_hypothesis: frozenset = frozenset()
    disputed_hypothesis: frozenset = frozenset()
    held_scores: tuple = ()
    rank_receipts: tuple = ()
    selected_model: str = ""


def _rank_check(a, b):
    both = np.isfinite(a).all(1) & np.isfinite(b).all(1)
    aa, bb = a[both], b[both]
    blocks = np.array_split(np.arange(len(aa)), 3)
    if min(map(len, blocks)) < 32:
        return False, ()

    def covariance(u, v):
        u = u - u.mean(0)
        v = v - v.mean(0)
        C = u.T @ v / len(u)
        return (C + C.T) / 2

    S = covariance(aa, bb)
    eig = np.linalg.eigvalsh(S)
    dev = max(np.linalg.norm(covariance(aa[i], bb[i]) - S, ord=2) for i in blocks)
    # Deterministic stability on the observed calibration blocks, not
    # a population confidence bound or authentication of independence.
    passed = bool(eig[0] > max(1e-10, 0.02 * eig[-1], dev))
    return passed, (len(aa), float(eig[0]), float(eig[-1]), float(dev))


def _grid(actual, a, b, ticks, center, scale, ac, bc):
    n = int(ticks[-1] - ticks[0] + 1)
    if n > min(1800, 3 * len(ticks)) or n < 250:
        return None
    d, q = actual.shape[1], a.shape[1]
    ix = ticks - ticks[0]
    observed = np.full((n, d + q), np.nan)
    observed[ix, :d] = (actual - center) / scale
    ae = np.full((n, q), np.nan)
    be = ae.copy()
    ae[ix], be[ix] = a - ac, b - bc
    ids = np.full(observed.shape, -1, dtype=int)
    unknown = ~np.isfinite(observed)
    ids[unknown] = np.arange(unknown.sum())
    return observed, ids, ae, be


def _fit(actual, a, b, ticks, p, adaptive):
    d, q = actual.shape[1], a.shape[1]
    moment = _calibrate(a, b, ticks)
    if moment is None:
        return None
    _, _, S, F, Q, Ra, Rb = moment
    both = np.isfinite(a).all(1) & np.isfinite(b).all(1)
    ac, bc = a[both].mean(0), b[both].mean(0)
    center = np.nanmean(actual, axis=0)
    scale = np.nanstd(actual, axis=0)
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1e-10):
        return None
    state = _grid(actual, a, b, ticks, center, scale, ac, bc)
    if state is None:
        return None
    observed, ids, ae, be = state
    D = d + q
    n = len(observed)
    params = []
    for j in range(d):
        coef = np.zeros(1 + p * D)
        coef[1 + j] = 0.2
        params.append((coef, 0.0, 1.0))
    best = None
    for iteration in range(8):
        values, cov, obj = _posterior(
            observed, ids, ae, be, S, F, Q, Ra, Rb, params, p, d
        )
        if not np.isfinite(obj):
            break
        graph = _edges(params, p, d, q)
        k = sum(
            int(np.count_nonzero(coef)) + int(bool(rho)) + 1 for coef, rho, _ in params
        )
        score = obj + k * np.log(n) + 2 * len(graph) * np.log(max(2, p * (d - 1)))
        if iteration and (best is None or score < best[0]):
            best = (score, (center, scale, ac, bc, S, F, Q, Ra, Rb, params))
        if iteration == 7:
            break
        update = _mstep(_moments(values, ids, cov, p, d), p, d, q, params)
        if update is None:
            break
        if adaptive:
            fitted = _adapt(values, ids, cov, ae, be, d, F, Q, Ra, Rb)
            if fitted is not None:
                F, Q, Ra, Rb = fitted
        params = update
    return None if best is None else best[1]


def _score(parameters, actual, a, b, ticks, p, stop):
    """-2 log p(held physical | prefix physical, recorded sensors).

    Omitted Gaussian normalizing constants depend on held measured count
    alone, thus cancel exactly in the matched comparison.
    """
    center, scale, ac, bc, S, F, Q, Ra, Rb, params = parameters
    d = actual.shape[1]
    full = _grid(actual, a, b, ticks, center, scale, ac, bc)
    if full is None:
        return None
    masked = actual.copy()
    masked[stop:, :] = np.nan
    heldout = _grid(masked, a, b, ticks, center, scale, ac, bc)
    if heldout is None:
        return None

    def objective(state):
        obs, ids, ae, be = state
        return _posterior(obs, ids, ae, be, S, F, Q, Ra, Rb, params, p, d)[2]

    score = float(objective(full) - objective(heldout))
    return score if np.isfinite(score) else None


def _views(
    x,
    a,
    b,
    timestamps,
    view_a_timestamps,
    view_b_timestamps,
    period,
    raw,
    raw_timestamps,
):
    times = (
        np.arange(len(x)) * period
        if timestamps is None
        else np.asarray(timestamps, dtype=float)
    )
    ticks = _clock(times, len(x), period, times[0])

    def align(v, stamp):
        v = np.asarray(v, dtype=float)
        if v.ndim == 1:
            v = v[:, None]
        if stamp is None:
            if len(v) != len(ticks):
                raise ValueError("missing measurement clock")
            tv = ticks
        else:
            tv = _clock(stamp, len(v), period, times[0])
        return np.column_stack(
            [_aligned(v[:, j], tv, ticks) for j in range(v.shape[1])]
        )

    return (
        ticks,
        align(a, view_a_timestamps),
        align(b, view_b_timestamps),
        (None if raw is None else align(raw, raw_timestamps)),
    )


def _fold_inputs(x, raw, ticks, channel, stop, end, kwargs, p):
    """No validation-row observation enters paired transfer calibration."""
    if raw is None:
        return x[:stop].copy(), x[:end].copy()
    prep = prepare_paired(
        x[:stop],
        raw[:stop],
        channel,
        timestamps=ticks[:stop],
        raw_timestamps=ticks[:stop],
        sample_period=1.0,
        evidence_verified=kwargs.get("evidence_verified", False),
        declared_poles=kwargs.get("declared_poles"),
        recurrence_verified=kwargs.get("recurrence_verified", False),
        order=p,
    )
    if prep.state == "observed_only":
        return None
    actual = x[:end].copy()
    actual[:stop] = prep.values
    # Validation uses actual physical raw samples only, never derived labels.
    for index, ch in enumerate(prep.paired_channels):
        actual[stop:end, ch] = raw[stop:end, index]
    return prep.values, actual


def _material(scores):
    if len(scores) != 2:
        return False
    gains = [fixed - adaptive for _, fixed, adaptive, _ in scores]
    return bool(
        min(gains) > 0.0
        and sum(gains) >= max(2 * log(10), 0.01 * sum(n for *_, n in scores))
    )


def contract_hypotheses(
    x,
    view_a=None,
    view_b=None,
    timestamps=None,
    view_a_timestamps=None,
    view_b_timestamps=None,
    *,
    order=3,
    **kwargs,
):
    """Contract dispatch and predeclared held-time scored model selection.

    One calibrated driver: identical J graph. Two: fixed K unless independent
    clock-block prediction evidence supports the adaptive calibration instead.
    No score establishes graph identification or unconditional correctness.
    """
    call = dict(
        timestamps=timestamps,
        view_a_timestamps=view_a_timestamps,
        view_b_timestamps=view_b_timestamps,
        order=order,
        **kwargs,
    )
    a, b = np.asarray(view_a), np.asarray(view_b)

    def width(v):
        return 1 if v.ndim == 1 else v.shape[1] if v.ndim == 2 else 0

    q = width(a)
    if q == width(b) == 1:
        r = joint_sparse_hypotheses(x, view_a, view_b, **call)
        return ContractGraph(
            r.edge_lags, r.status, r.edge_lags, selected_model="scalar_J"
        )
    fixed = joint_adaptive_hypotheses(
        x, view_a, view_b, adapt_calibration=False, **call
    )
    fg = fixed.edge_lags

    def fallback(reason, rank=(), scores=(), adaptive=None):
        ag = frozenset() if adaptive is None else adaptive.edge_lags
        return ContractGraph(
            fg,
            reason,
            fg,
            ag,
            fg & ag if adaptive is not None else frozenset(),
            fg ^ ag if adaptive is not None else frozenset(),
            scores,
            rank,
            "vector_fixed",
        )

    if (
        q != 2
        or width(b) != 2
        or fixed.status != "conditional_joint_adaptive_hypotheses_only"
    ):
        return fallback(fixed.status)
    adaptive = joint_adaptive_hypotheses(
        x, view_a, view_b, adapt_calibration=True, **call
    )
    ag = adaptive.edge_lags
    if adaptive.status != "conditional_joint_adaptive_hypotheses_only":
        return fallback("adaptive_fit_unresolved", adaptive=adaptive)
    if fg == ag:
        return fallback("vector_fixed_agreement", adaptive=adaptive)
    x = np.asarray(x, dtype=float)
    try:
        ticks, a, b, raw = _views(
            x,
            view_a,
            view_b,
            timestamps,
            view_a_timestamps,
            view_b_timestamps,
            kwargs.get("sample_period", 1.0),
            kwargs.get("raw"),
            kwargs.get("raw_timestamps"),
        )
        n = len(x)
        block = int(0.15 * n)
        folds = [(n - 2 * block, n - block), (n - block, n)]
        if folds[0][0] < 250 or block < 30:
            return fallback("held_clock_scope_insufficient", adaptive=adaptive)
        ranks = []
        for stop, _ in folds:
            ok, receipt = _rank_check(a[:stop], b[:stop])
            ranks.append(receipt)
            if not ok:
                return fallback(
                    "replicate_rank_unresolved", tuple(ranks), adaptive=adaptive
                )
        scores = []
        for stop, end in folds:
            vals = _fold_inputs(
                x, raw, ticks, kwargs.get("channel"), stop, end, kwargs, order
            )
            if vals is None:
                return fallback(
                    "held_transfer_scope_unresolved",
                    tuple(ranks),
                    tuple(scores),
                    adaptive,
                )
            train, all_values = vals
            count = np.isfinite(all_values[stop:]).sum(0)
            if np.min(count) < 12 or int(count.sum()) < 40:
                return fallback(
                    "held_measurements_insufficient",
                    tuple(ranks),
                    tuple(scores),
                    adaptive,
                )
            pair = []
            for adapt in (False, True):
                params = _fit(train, a[:stop], b[:stop], ticks[:stop], order, adapt)
                if params is None:
                    return fallback(
                        "held_train_fit_unresolved",
                        tuple(ranks),
                        tuple(scores),
                        adaptive,
                    )
                score = _score(
                    params, all_values, a[:end], b[:end], ticks[:end], order, stop
                )
                if score is None:
                    return fallback(
                        "held_score_unresolved", tuple(ranks), tuple(scores), adaptive
                    )
                pair.append(score)
            scores.append((end - stop, *pair, int(count.sum())))
    except (
        IndexError,
        ValueError,
        TypeError,
        np.linalg.LinAlgError,
        FloatingPointError,
    ):
        return fallback("held_numerics_unresolved", adaptive=adaptive)
    if _material(scores):
        return ContractGraph(
            ag,
            "adaptive_held_prediction_preferred",
            fg,
            ag,
            fg & ag,
            fg ^ ag,
            tuple(scores),
            tuple(ranks),
            "vector_adaptive",
        )
    return fallback(
        "fixed_no_material_held_prediction_gain", tuple(ranks), tuple(scores), adaptive
    )
