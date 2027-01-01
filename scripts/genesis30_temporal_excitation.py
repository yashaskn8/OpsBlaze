"""Offline lag response moments under explicitly documented exogenous inputs.

No live intervention, operational instruction or universal causal claim.
"""

from dataclasses import dataclass
import numpy as np

from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_paired import _aligned, _clock


@dataclass(frozen=True)
class Excited:
    edge_lags: frozenset
    status: str
    supported_edges: frozenset = frozenset()
    uncertain_edges: tuple = ()
    intervals: tuple = ()
    minimum_pairs: int = 0
    first_stage_gains: tuple = ()
    derived_counts: tuple = ()


def _stats(x, u):
    """Per-response/input pair sums on actual observed intersections."""
    ax = np.isfinite(x).astype(float)
    au = np.isfinite(u).astype(float)
    vx = np.where(ax, x, 0.0)
    vu = np.where(au, u, 0.0)
    return np.stack([ax.T @ au, vx.T @ au, ax.T @ vu, ax.T @ (vu * vu), vx.T @ vu])


def _responses(stats, order, horizon, gains):
    count, sx, su, su2, sxu = stats.transpose(1, 0, 2, 3)
    den = np.maximum(count, 1.0)
    var = su2 - su * su / den
    if np.any(count < 64) or np.any(var <= 1.0e-9):
        return None
    h = (sxu - sx * su / den) / var
    # Stats includes two future-input placebo horizons, then 0..horizon.
    H = h[2:]
    estimated = np.diag(H[0])
    if gains is None:
        gain = estimated
    else:
        gain = np.asarray(gains, dtype=float)
    if np.any(~np.isfinite(gain)) or np.any(np.abs(gain) < 1.0e-7):
        return None
    model = H.copy()
    model[0] = np.diag(gain)
    d = len(gain)
    rows = []
    for t in range(1, horizon + 1):
        rows.append(
            np.column_stack(
                [
                    model[t - k].T if t >= k else np.zeros((d, d))
                    for k in range(1, order + 1)
                ]
            )
        )
    A = np.vstack(rows)
    B = np.vstack([model[t].T for t in range(1, horizon + 1)])
    if np.linalg.cond(A) > 1.0e4:
        return None
    beta = np.linalg.lstsq(A, B, rcond=None)[0]
    raw = h[:3].copy()
    return A, B, beta, raw, estimated, gain, int(np.min(count))


def _sparse(A, b, var, n, order, d):
    """Orthogonal partial-residual support search with fixed code-length."""
    w = 1.0 / np.sqrt(np.maximum(var, 1.0e-10))
    M = A * w[:, None]
    y = b * w
    p = M.shape[1]
    support = []
    penalty = np.log(n) + 2 * np.log(max(2, p))

    def fit(ids):
        if not ids:
            return float(y @ y), np.zeros(0)
        beta, _, rank, _ = np.linalg.lstsq(M[:, ids], y, rcond=None)
        if rank != len(ids):
            return np.inf, None
        err = y - M[:, ids] @ beta
        return float(err @ err), beta

    cost, _ = fit(support)
    for _ in range(p):
        choices = []
        for j in range(p):
            if j in support:
                continue
            value, _ = fit(support + [j])
            choices.append((value, j))
        if not choices:
            break
        value, j = min(choices)
        if cost - value <= penalty:
            break
        support.append(j)
        cost = value
    while support:
        trials = [(fit([i for i in support if i != j])[0], j) for j in support]
        value, j = min(trials)
        if value - cost >= penalty:
            break
        support.remove(j)
        cost = value
    _, coef = fit(support)
    if coef is None:
        return None
    out = np.zeros(p)
    out[support] = coef
    return out


def _estimate(x, excitation, ticks, uticks, order, gains):
    n, d = x.shape
    horizon = order + 4
    if n < max(360, 10 * d * order):
        return None, "insufficient_excitation_window"
    lagged = [
        np.column_stack(
            [_aligned(excitation[:, j], uticks, ticks - h) for j in range(d)]
        )
        for h in range(-2, horizon + 1)
    ]
    width = max(24, 3 * order, 2 * int(n ** (1 / 3)))
    blocks = [
        np.stack([_stats(x[i : i + width], u[i : i + width]) for u in lagged])
        for i in range(0, n, width)
    ]
    if len(blocks) < 12:
        return None, "insufficient_uncertainty_blocks"
    blocks = np.asarray(blocks)
    full = _responses(blocks.sum(0), order, horizon, gains)
    if full is None:
        return None, "weak_or_rank_deficient_first_stage"
    A, B, beta, raw, estimate, gain, pairs = full
    rng = np.random.default_rng(414293)
    coeff = []
    resid = []
    checks = []
    boot = rng.multinomial(len(blocks), np.full(len(blocks), 1 / len(blocks)), 192)
    for weights in boot:
        row = _responses(np.tensordot(weights, blocks, axes=1), order, horizon, gains)
        if row is None:
            continue
        am, bm, cm, placebo, _, _, _ = row
        coeff.append(cm)
        resid.append(bm - am @ beta)
        checks.append(placebo)
    if len(coeff) < 160:
        return None, "uncertainty_fit_unstable"
    coeff = np.asarray(coeff)
    resid = np.asarray(resid)
    checks = np.asarray(checks)
    # First-stage and anti-causal guard. Observational null diagnostics
    # cannot establish independent excitation/exclusion; they can contradict
    # a predeclared design. Use empirical block variation, not target labels.
    raw_se = checks.std(0, ddof=1)
    raw_se = np.maximum(raw_se, 1.0e-8)
    if np.any(np.abs(estimate) < 5 * np.diag(raw_se[2])):
        return None, "weak_excitation_first_stage"
    off = ~np.eye(d, dtype=bool)
    if (
        np.any(np.abs(raw[:2]) > 5 * raw_se[:2])
        or np.any(np.abs(raw[2][off]) > 5 * raw_se[2][off])
        or (
            gains is not None
            and np.any(np.abs(estimate - gain) > 5 * np.diag(raw_se[2]))
        )
    ):
        return None, "excitation_design_contradicted"
    variance = np.var(resid, axis=0, ddof=1)
    se = np.maximum(coeff.std(0, ddof=1), 1.0e-9)
    maxima = np.max(np.abs(coeff - beta[None, :, :]) / se[None, :, :], axis=(1, 2))
    q = float(np.quantile(maxima, 0.95))
    lo = beta - q * se
    hi = beta + q * se
    labels = []
    supported = set()
    uncertain = []
    intervals = []
    for j in range(d):
        # Conditional sparse point hypothesis is separate from the
        # simultaneous approximate interval that supports an edge.
        c = _sparse(A, B[:, j], variance[:, j], pairs, order, d)
        if c is None:
            return None, "conditional_support_fit_unresolved"
        for i, (lower, upper) in enumerate(zip(lo[:, j], hi[:, j], strict=True)):
            u, k = int(i % d), int(i // d + 1)
            if u == j:
                continue
            if c[i] != 0:
                labels.append((u, j, k))
                if lower > 0 or upper < 0:
                    supported.add((u, j, k))
                else:
                    uncertain.append((u, j, k))
            intervals.append((u, j, k, float(lower), float(upper)))
    return (
        frozenset(labels),
        frozenset(supported),
        tuple(uncertain),
        tuple(intervals),
        pairs,
        tuple(map(float, gain)),
    ), "conditional_excitation_lag_hypotheses_only"


def excited_hypotheses(
    x,
    excitation=None,
    timestamps=None,
    excitation_timestamps=None,
    *,
    sample_period=1.0,
    raw=None,
    channel=None,
    raw_timestamps=None,
    evidence_verified=False,
    declared_poles=None,
    recurrence_verified=False,
    state_scope_verified=False,
    excitation_scope_verified=False,
    white_excitation_verified=False,
    noninformative_missingness=False,
    known_gains=None,
    order=6,
):
    """Use only externally established exogenous recorded excitation evidence.

    excitation_scope_verified declares each column is the same recorded
    one-to-one contemporaneous excitation of its corresponding service,
    excluded from other current channels and all latent/structural errors,
    with no anticipatory response and stationary stable linear lag dynamics.
    white_excitation_verified declares mutually independent white inputs.
    These are eligibility assertions, never established by moment fit.
    """
    x = np.asarray(x, dtype=float)
    derived = ()
    if raw is not None:
        kw = dict(
            timestamps=timestamps,
            raw_timestamps=raw_timestamps,
            sample_period=sample_period,
            evidence_verified=evidence_verified,
            declared_poles=declared_poles,
            recurrence_verified=recurrence_verified,
            order=order,
        )
        p = prepare_paired(x, raw, channel, **kw)
        actual = p.values
        derived = p.derived_counts
        base = hierarchical_hypotheses(x, raw, channel, **kw).edge_lags
        if p.state == "observed_only":
            return Excited(base, "unresolved_calibrated_state", derived_counts=derived)
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return Excited(frozenset(), "invalid_observed_scope")
        actual = x

    def prior(reason):
        return Excited(base, reason, derived_counts=derived)

    if not all(
        v is True
        for v in (
            state_scope_verified,
            excitation_scope_verified,
            white_excitation_verified,
        )
    ):
        return prior("excitation_or_state_contract_missing")
    if x.ndim != 2 or not 2 <= x.shape[1] <= 8 or not 360 <= len(x) <= 5000:
        return prior("excitation_window_limit")
    try:
        U = np.asarray(excitation, dtype=float)
        if U.ndim != 2 or U.shape[1] != x.shape[1] or not 1 <= len(U) <= 20000:
            return prior("excitation_shape_invalid")
        times = (
            np.arange(len(x)) * sample_period
            if timestamps is None
            else np.asarray(timestamps, dtype=float)
        )
        ticks = _clock(times, len(x), sample_period, times[0])
        if excitation_timestamps is None:
            if len(U) != len(ticks):
                return prior("excitation_clock_missing")
            uticks = ticks
        else:
            uticks = _clock(excitation_timestamps, len(U), sample_period, times[0])
        gains = None if known_gains is None else np.asarray(known_gains, dtype=float)
        if gains is not None and (
            gains.shape != (x.shape[1],) or not np.isfinite(gains).all()
        ):
            return prior("known_gain_scope_invalid")
    except (ValueError, TypeError, IndexError):
        return prior("excitation_clock_or_shape_invalid")
    if (
        not np.isfinite(actual).all()
        or not np.isfinite(U).all()
        or not np.all(np.diff(ticks) == 1)
        or not np.array_equal(uticks, ticks)
    ) and noninformative_missingness is not True:
        return prior("missingness_contract_not_established")
    proposal, why = _estimate(actual, U, ticks, uticks, order, gains)
    if proposal is None:
        return prior(why)
    edges, supported, uncertain, intervals, pairs, gain = proposal
    return Excited(edges, why, supported, uncertain, intervals, pairs, gain, derived)
