"""Joint Gaussian missing-state structural support hypotheses, research only.

Condition actual physical observations exactly. Missing counter states and
absent ticks remain random variables with posterior uncertainty. Sparse
visible lag supports are optimized individually, not selected from a few
whole-graph candidates. Requires externally established Gaussian scope.
"""

from dataclasses import dataclass
import numpy as np
from scipy.linalg import cholesky_banded, cho_solve_banded

from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_paired import _aligned, _clock
from scripts.genesis24_temporal_corrected import _mean_proxy
from scripts.genesis28_temporal_latent_em import _calibrate


@dataclass(frozen=True)
class JointSparse:
    edge_lags: frozenset
    status: str
    competing_edge_lags: tuple = ()
    latent_missing_counts: tuple = ()
    scores: tuple = ()
    derived_counts: tuple = ()


def _selected(L):
    """Selected inverse within Cholesky band; vectorized Takahashi recurrence."""
    band, n = L.shape[0] - 1, L.shape[1]
    S = np.zeros_like(L)
    for i in range(n - 1, -1, -1):
        k = np.arange(i + 1, min(n, i + band + 1))
        if len(k):
            w = L[1 : len(k) + 1, i] / L[0, i]
            block = S[
                np.abs(k[:, None] - k[None, :]), np.minimum(k[:, None], k[None, :])
            ]
            S[1 : len(k) + 1, i] = -w @ block
            S[0, i] = 1.0 / L[0, i] ** 2 - w @ S[1 : len(k) + 1, i]
        else:
            S[0, i] = 1.0 / L[0, i] ** 2
    return S


def _posterior(observed, ids, a, b, var, phi, va, vb, params, p):
    """Condition joint precision on observed x entries without tiny-noise fill."""
    n, D = observed.shape
    d = D - 1
    nu = int((ids >= 0).sum())
    band = min((p + 2) * D, nu - 1)
    Q = np.zeros((band + 1, nu))
    r = np.zeros(nu)
    const = 0.0
    z = ids[:, d]
    Q[0, z[0]] += 1.0 / var
    innovation = var * (1 - phi * phi)
    Q[0, z[:-1]] += phi * phi / innovation
    Q[0, z[1:]] += 1.0 / innovation
    np.add.at(Q, (z[1:] - z[:-1], z[:-1]), -phi / innovation)
    for v, noise in [(a, va), (b, vb)]:
        ok = np.isfinite(v)
        Q[0, z[ok]] += 1.0 / noise
        r[z[ok]] += v[ok] / noise
    # Broad independent initial-state prior for conditional Gaussian model.
    initial = ids[: p + 1, :d]
    unknown = initial[initial >= 0]
    Q[0, unknown] += 0.25
    rows = np.arange(p + 1, n)
    terms = [(k, u) for k in range(1, p + 1) for u in range(D)]
    for j, (coef, rho, sigma) in enumerate(params):
        # Intercept is already transformed by the error AR operator.
        weights = {(0, j): 1.0, (1, j): -rho}
        for (k, u), w in zip(terms, coef[1:], strict=True):
            if w == 0.0:
                continue
            weights[k, u] = weights.get((k, u), 0.0) - w
            weights[k + 1, u] = weights.get((k + 1, u), 0.0) + rho * w
        weights = {k: v for k, v in weights.items() if v != 0.0}
        known = np.full(len(rows), -coef[0])
        parts = []
        for (k, u), w in weights.items():
            pos = rows - k
            index = ids[pos, u]
            value = observed[pos, u]
            known += w * np.where(index < 0, value, 0.0)
            parts.append((index, w))
        const += float(known @ known) / sigma + len(rows) * np.log(sigma)
        for pos, (i, w) in enumerate(parts):
            ok = i >= 0
            np.add.at(r, i[ok], -w * known[ok] / sigma)
            for j2, v in parts[pos:]:
                both = ok & (j2 >= 0)
                left = i[both]
                right = j2[both]
                np.add.at(
                    Q, (np.abs(left - right), np.minimum(left, right)), w * v / sigma
                )
    L = cholesky_banded(Q, lower=True, check_finite=False)
    mean = cho_solve_banded((L, True), r, check_finite=False)
    obj = const + 2 * float(np.log(L[0]).sum()) - float(r @ mean)
    values = observed.copy()
    mask = ids >= 0
    values[mask] = mean[ids[mask]]
    return values, _selected(L), obj


def _gram(left, right, il, ir, S):
    """Expected product of aligned feature vectors; observed covariance is zero."""
    G = left.T @ right
    for j in range(G.shape[0]):
        a = il[:, j]
        for k in range(G.shape[1]):
            b = ir[:, k]
            ok = (a >= 0) & (b >= 0)
            if ok.any():
                aa = a[ok]
                bb = b[ok]
                G[j, k] += np.sum(S[np.abs(aa - bb), np.minimum(aa, bb)])
    return G


def _moments(values, ids, S, p):
    n, D = values.shape
    d = D - 1
    rows = np.arange(p + 1, n)
    terms = [(0, j) for j in range(d)] + [
        (k, u) for k in range(1, p + 1) for u in range(D)
    ]

    def design(arr, shift):
        return np.column_stack([arr[rows - k - shift, u] for k, u in terms])

    a, b = design(values, 0), design(values, 1)
    ia, ib = design(ids, 0), design(ids, 1)
    return (
        _gram(a, a, ia, ia, S),
        _gram(a, b, ia, ib, S),
        _gram(b, b, ib, ib, S),
        a.sum(0),
        b.sum(0),
        len(rows),
    )


def _solve(G, ids):
    A = G[np.ix_(ids, ids)]
    b = G[ids, 0]
    if np.linalg.cond(A) > 1.0e9:
        return None
    inv = np.linalg.inv(A)
    coef = inv @ b
    rss = float(G[0, 0] - b @ coef)
    if not np.isfinite(rss) or rss <= 1.0e-10:
        return None
    return rss, coef, inv


def _support(G, n, mandatory, candidates, penalty, initial):
    # Forward support addition via conditional residual projections; exact
    # backward deletion. Compare penalized expected complete-data objective.
    ids = list(mandatory) + list(dict.fromkeys(initial))
    fit = _solve(G, ids)
    if fit is None:
        return None
    for _ in range(len(candidates)):
        rss, beta, inv = fit
        active = set(ids)
        outside = [i for i in candidates if i not in active]
        if not outside:
            break
        proj = G[np.ix_(ids, outside)]
        cross = G[outside, 0] - G[np.ix_(outside, ids)] @ beta
        diag = np.diag(G)[outside] - np.sum(proj * (inv @ proj), axis=0)
        gain = np.where(diag > 1.0e-10, cross * cross / np.maximum(diag, 1.0e-10), 0.0)
        rewards = n * np.log(rss / np.maximum(rss - gain, 1.0e-10)) - penalty[outside]
        k = int(np.argmax(rewards))
        if rewards[k] <= 0:
            break
        trial = ids + [outside[k]]
        new = _solve(G, trial)
        if new is None:
            break
        ids = trial
        fit = new
    while True:
        rss, beta, inv = fit
        removable = [j for j, i in enumerate(ids) if i in candidates]
        if not removable:
            break
        delta = beta[removable] ** 2 / np.diag(inv)[removable]
        improve = penalty[np.asarray(ids)[removable]] - n * np.log1p(delta / rss)
        k = int(np.argmax(improve))
        if improve[k] <= 0:
            break
        trial = ids.copy()
        del trial[removable[k]]
        new = _solve(G, trial)
        if new is None:
            break
        ids = trial
        fit = new
    rss, beta, _ = fit
    return n * np.log(rss / n) + float(sum(penalty[ids])), ids, beta, rss


def _mstep(mom, p, d, prior):
    g00, g01, g11, mu0, mu1, n = mom
    D = d + 1
    params = []
    for j in range(d):
        cols = [j, *range(d, d + p * D)]
        # Gram order: response, intercept, every physical/nuisance lag.
        G00 = g00[np.ix_(cols, cols)]
        G01 = g01[np.ix_(cols, cols)]
        G11 = g11[np.ix_(cols, cols)]
        mandatory = [1, *[2 + k * D + d for k in range(p)]]
        phys = [2 + k * D + u for k in range(p) for u in range(d)]
        penalty = np.full(2 + p * D, np.log(n))
        penalty[phys] += 2 * np.log(max(2, p * (d - 1)))
        penalty[mandatory] = 0.0
        previous = [i for i in phys if prior[j][0][i - 1] != 0.0]
        options = []
        for rho in (-0.7, -0.35, 0.0, 0.35, 0.7):
            matrix = G00 - rho * (G01 + G01.T) + rho * rho * G11
            means = (mu0 - rho * mu1)[cols]
            G = np.zeros((2 + p * D, 2 + p * D))
            sel = np.r_[0, np.arange(2, 2 + p * D)]
            G[np.ix_(sel, sel)] = matrix
            G[1, 1] = n
            G[1, sel] = means
            G[sel, 1] = means
            for init in [[], previous]:
                result = _support(G, n, mandatory, phys, penalty, init)
                if result is None:
                    continue
                score, ids, beta, rss = result
                coef = np.zeros(1 + p * D)
                coef[np.asarray(ids) - 1] = beta
                options.append(
                    (score + bool(rho) * np.log(n), (coef, rho, max(rss / n, 1.0e-9)))
                )
        if not options:
            return None
        params.append(min(options, key=lambda r: r[0])[1])
    # Externally declared stationary lag model. Don't accept an unstable
    # physical autoregression merely because its finite-grid fit is possible.
    companion = np.zeros((d * p, d * p))
    D = d + 1
    for j, (coef, _, _) in enumerate(params):
        for k in range(p):
            companion[j, k * d : (k + 1) * d] = coef[1 + k * D : 1 + k * D + d]
    if p > 1:
        companion[d:, :-d] = np.eye(d * (p - 1))
    if np.max(np.abs(np.linalg.eigvals(companion))) >= 0.995:
        return None
    return params


def _edges(params, p, d):
    return frozenset(
        (u, j, k + 1)
        for j, (coef, _, _) in enumerate(params)
        for k in range(p)
        for u in range(d)
        if u != j and coef[1 + k * (d + 1) + u] != 0.0
    )


def _rank(actual, a, b, ticks, p):
    d = actual.shape[1]
    D = d + 1
    n = int(ticks[-1] - ticks[0] + 1)
    mean_proxy = _mean_proxy(a[:, None], b[:, None])
    h = _lag_views(np.column_stack([actual, mean_proxy]), ticks, 1.0, p + 2)
    anchor = frozenset(e for e in _clock_innovations(h, p) if max(e[0], e[1]) < d)
    dense = set()
    for j in range(d):
        fit = _dense(h, p, j)
        if fit is not None:
            dense.update(e for e in fit[0] if e[0] < d)
        else:
            dense.update(e for e in anchor if e[1] == j)
    choices = [anchor, frozenset(dense)]
    if n > min(1800, 3 * len(ticks)) or n < 250:
        return JointSparse(
            anchor, "joint_grid_scope_limit", tuple(dict.fromkeys(choices))
        )
    calibrated = _calibrate(a, b, ticks)
    if calibrated is None:
        return JointSparse(
            anchor, "joint_driver_calibration_unresolved", tuple(dict.fromkeys(choices))
        )
    ac, bc, var, phi, va, vb = calibrated
    center = np.nanmean(actual, axis=0)
    scale = np.nanstd(actual, axis=0)
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1.0e-10):
        return JointSparse(
            anchor, "physical_state_scale_unresolved", tuple(dict.fromkeys(choices))
        )
    grid = ticks - ticks[0]
    observed = np.full((n, D), np.nan)
    observed[grid, :d] = (actual - center) / scale
    ae = np.full(n, np.nan)
    be = np.full(n, np.nan)
    ae[grid] = ac
    be[grid] = bc
    missing = tuple(map(int, np.sum(~np.isfinite(observed[:, :d]), axis=0)))
    ids = np.full((n, D), -1, dtype=int)
    ids[~np.isfinite(observed)] = np.arange(np.sum(~np.isfinite(observed)))
    # Stable observation-free initial model: only mild own physical memory.
    # Missing states are never replaced with point observations. All later
    # support choices use the exact conditional expected complete data.
    params = []
    for j in range(d):
        coef = np.zeros(1 + p * D)
        coef[1 + j] = 0.2
        params.append((coef, 0.0, 1.0))
    best = None
    scores = []
    for _ in range(7):
        try:
            means, S, obj = _posterior(
                observed, ids, ae, be, var, phi, va, vb, params, p
            )
        except (np.linalg.LinAlgError, ValueError, FloatingPointError):
            break
        if not np.isfinite(obj):
            break
        graph = _edges(params, p, d)
        choices.append(graph)
        pcount = sum(
            int(np.count_nonzero(coef)) + int(bool(rho)) + 1 for coef, rho, _ in params
        )
        score = obj + pcount * np.log(n) + 2 * len(graph) * np.log(max(2, p * (d - 1)))
        # The zero-edge initialization is a latent numerical starting point,
        # not a qualified graph candidate before a completed M-step.
        if _ > 0 and (best is None or score < best[0]):
            best = (float(score), graph)
        scores.append((float(score), len(graph)))
        update = _mstep(_moments(means, ids, S, p), p, d, params)
        if update is None:
            break
        params = update
    if best is None:
        return JointSparse(
            anchor,
            "joint_sparse_fit_unresolved",
            tuple(dict.fromkeys(choices)),
            missing,
            tuple(scores),
        )
    return JointSparse(
        best[1],
        "conditional_joint_sparse_hypotheses_only",
        tuple(dict.fromkeys(choices)),
        missing,
        tuple(scores),
    )


def joint_sparse_hypotheses(
    x,
    view_a=None,
    view_b=None,
    timestamps=None,
    view_a_timestamps=None,
    view_b_timestamps=None,
    *,
    sample_period=1.0,
    raw=None,
    channel=None,
    raw_timestamps=None,
    evidence_verified=False,
    declared_poles=None,
    recurrence_verified=False,
    replicate_scope_verified=False,
    state_scope_verified=False,
    noninformative_missingness=False,
    white_errors_verified=False,
    gaussian_ar_scope_verified=False,
    order=6,
):
    """Trusted scope: stationary linear Gaussian lag dynamics, one AR(1)
    nuisance driver, independent calibrated replicate errors, actual measured
    physical states, externally justified noninformative missingness. No
    causal certificate, no authentication of these requirements.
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
        pre = prepare_paired(x, raw, channel, **kw)
        actual = pre.values
        derived = pre.derived_counts
        base = hierarchical_hypotheses(x, raw, channel, **kw).edge_lags
        if pre.state == "observed_only":
            return JointSparse(
                base, "unresolved_calibrated_state", derived_counts=derived
            )
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return JointSparse(frozenset(), "invalid_observed_scope")
        actual = x

    def fallback(reason):
        return JointSparse(base, reason, derived_counts=derived)

    if not all(
        s is True
        for s in (
            replicate_scope_verified,
            state_scope_verified,
            white_errors_verified,
            gaussian_ar_scope_verified,
        )
    ):
        return fallback("joint_gaussian_scope_not_established")
    if (
        actual.ndim != 2
        or len(actual) < 250
        or len(actual) > 1800
        or not 2 <= actual.shape[1] <= 5
        or not 1 <= order <= 6
    ):
        return fallback("joint_grid_scope_limit")
    try:
        a, b = (np.asarray(v, dtype=float) for v in (view_a, view_b))
        if a.ndim == 2 and a.shape[1] == 1:
            a = a[:, 0]
        if b.ndim == 2 and b.shape[1] == 1:
            b = b[:, 0]
        if a.ndim != 1 or b.ndim != 1:
            return fallback("single_replicate_driver_required")
        times = (
            np.arange(len(x)) * sample_period
            if timestamps is None
            else np.asarray(timestamps, dtype=float)
        )
        ticks = _clock(times, len(x), sample_period, times[0])

        def align(v, stamp):
            if stamp is None:
                if len(v) != len(ticks):
                    raise ValueError("missing replicate clock")
                tv = ticks
            else:
                tv = _clock(stamp, len(v), sample_period, times[0])
            return _aligned(v, tv, ticks)

        a = align(a, view_a_timestamps)
        b = align(b, view_b_timestamps)
    except (ValueError, TypeError, IndexError):
        return fallback("invalid_replicate_clock_or_shape")
    if (
        not all(np.isfinite(v).all() for v in (actual, a, b))
        or not np.all(np.diff(ticks) == 1)
    ) and noninformative_missingness is not True:
        return fallback("missingness_contract_not_established")
    r = _rank(actual, a, b, ticks, order)
    return JointSparse(
        r.edge_lags,
        r.status,
        r.competing_edge_lags,
        r.latent_missing_counts,
        r.scores,
        derived,
    )
