"""Research-only coupled Gaussian lag inference with replicated latent states.

Two independent sensor families have calibrated unit/identity maps to one or
two drivers. Correlation within each family and among drivers is permitted.
Missing latent/physical coordinates are integrated; never promoted to evidence.
"""

from dataclasses import dataclass
import numpy as np
from scipy.linalg import cholesky_banded, cho_solve_banded
from scipy.optimize import minimize_scalar

from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_paired import _aligned, _clock
from scripts.genesis24_temporal_corrected import _mean_proxy
from scripts.genesis29_temporal_joint_sparse import _gram, _selected, _solve, _support


@dataclass(frozen=True)
class AdaptiveStates:
    edge_lags: frozenset
    status: str
    fused_dense: frozenset = frozenset()
    smoothed_dense: frozenset = frozenset()
    fused_innovations: frozenset = frozenset()
    stable_hypothesis: frozenset = frozenset()
    disputed_hypothesis: frozenset = frozenset()
    candidates: tuple = ()
    scores: tuple = ()
    missing_physical: tuple = ()
    derived_counts: tuple = ()
    calibration_updates: int = 0


def _positive(matrix, *, initial=False):
    """Finite-sample initialization may floor small unidentified eigenvalues.

    Grossly negative covariance estimates are rejected rather than repaired.
    Floors are numerical (relative 1e-4), not graph-selection thresholds.
    """
    matrix = (matrix + matrix.T) / 2
    if not np.isfinite(matrix).all():
        return None
    values, vectors = np.linalg.eigh(matrix)
    unit = max(float(np.max(np.abs(values))), 1e-10)
    if values[-1] <= 1e-10 or values[0] < (-0.10 if initial else -1e-7) * unit:
        return None
    return (vectors * np.maximum(values, 1e-4 * unit)) @ vectors.T


def _stable(F):
    return np.isfinite(F).all() and np.max(np.abs(np.linalg.eigvals(F))) < 0.97


def _calibrate(a, b, ticks):
    q = a.shape[1]
    both = np.isfinite(a).all(1) & np.isfinite(b).all(1)
    if both.sum() < max(96, 30 * q):
        return None
    a = a - a[both].mean(0)
    b = b - b[both].mean(0)
    aa, bb = a[both], b[both]
    m = len(aa)
    S = _positive((aa.T @ bb + bb.T @ aa) / (2 * m), initial=True)
    if S is None:
        return None
    Ra = _positive(aa.T @ aa / m - S, initial=True)
    Rb = _positive(bb.T @ bb / m - S, initial=True)
    if Ra is None or Rb is None:
        return None
    past = np.flatnonzero(np.diff(ticks) == 1)
    current = past + 1
    c1 = np.isfinite(a[current]).all(1) & np.isfinite(b[past]).all(1)
    c2 = np.isfinite(b[current]).all(1) & np.isfinite(a[past]).all(1)
    if min(c1.sum(), c2.sum()) < max(64, 20 * q):
        return None
    cross = (
        a[current[c1]].T @ b[past[c1]] / c1.sum()
        + b[current[c2]].T @ a[past[c2]] / c2.sum()
    ) / 2
    F = np.linalg.solve(S, cross.T).T
    if not _stable(F):
        return None
    Q = _positive(S - F @ S @ F.T, initial=True)
    if Q is None:
        return None
    return a, b, S, F, Q, Ra, Rb


def _add_block(precision, ix, weight):
    """Add W to indexed rows/cols, once per symmetric lower triangle."""
    for u in range(ix.shape[1]):
        for v in range(u, ix.shape[1]):
            a, b = ix[:, u], ix[:, v]
            np.add.at(precision, (np.abs(a - b), np.minimum(a, b)), weight[u, v])


def _patterns(view):
    masks = np.isfinite(view)
    return [
        (np.flatnonzero(np.all(masks == pattern, axis=1)), np.flatnonzero(pattern))
        for pattern in np.unique(masks, axis=0)
        if pattern.any()
    ]


def _latent_prior(z, a, b, S, F, Q, Ra, Rb, precision, h):
    """Construct full vector latent dynamics and visible sensor likelihood."""
    n, q = z.shape
    prec = np.linalg.inv(Q)
    initial = np.linalg.inv(S)
    _add_block(precision, z[:1], initial)
    # [z_previous,z_current] -> z_current-F z_previous
    C = np.column_stack([-F, np.eye(q)])
    _add_block(precision, np.column_stack([z[:-1], z[1:]]), C.T @ prec @ C)
    const = np.linalg.slogdet(S)[1] + (n - 1) * np.linalg.slogdet(Q)[1]
    for view, R in [(a, Ra), (b, Rb)]:
        for rows, cols in _patterns(view):
            obs = view[np.ix_(rows, cols)]
            Rt = R[np.ix_(cols, cols)]
            inv = np.linalg.inv(Rt)
            zi = z[np.ix_(rows, cols)]
            _add_block(precision, zi, inv)
            np.add.at(h, zi.ravel(), (obs @ inv).ravel())
            const += (
                float(np.sum((obs @ inv) * obs)) + len(rows) * np.linalg.slogdet(Rt)[1]
            )
    return const


def _posterior(
    observed, ids, a, b, S, F, Q, Ra, Rb, params, p, d, *, latent_only=False
):
    n, D = observed.shape
    nu = int((ids >= 0).sum())
    precision = np.zeros((min((p + 2) * D, nu - 1) + 1, nu))
    h = np.zeros(nu)
    const = _latent_prior(ids[:, d:], a, b, S, F, Q, Ra, Rb, precision, h)
    if not latent_only:
        initial = ids[: p + 1, :d]
        unknown = initial[initial >= 0]
        precision[0, unknown] += 0.25
        const += len(unknown) * np.log(4.0)
        rows = np.arange(p + 1, n)
        terms = [(k, u) for k in range(1, p + 1) for u in range(D)]
        for j, (coef, rho, sigma) in enumerate(params):
            weights = {(0, j): 1.0, (1, j): -rho}
            for (k, u), w in zip(terms, coef[1:], strict=True):
                if w:
                    weights[k, u] = weights.get((k, u), 0.0) - w
                    weights[k + 1, u] = weights.get((k + 1, u), 0.0) + rho * w
            parts = []
            known = np.full(len(rows), -coef[0])
            for (k, u), w in weights.items():
                if not w:
                    continue
                idx = ids[rows - k, u]
                vals = observed[rows - k, u]
                known += w * np.where(idx < 0, vals, 0.0)
                parts.append((idx, w))
            const += float(known @ known) / sigma + len(rows) * np.log(sigma)
            for k, (ii, w) in enumerate(parts):
                ok = ii >= 0
                np.add.at(h, ii[ok], -w * known[ok] / sigma)
                for jj, v in parts[k:]:
                    ok2 = ok & (jj >= 0)
                    left, right = ii[ok2], jj[ok2]
                    np.add.at(
                        precision,
                        (np.abs(left - right), np.minimum(left, right)),
                        w * v / sigma,
                    )
    L = cholesky_banded(precision, lower=True, check_finite=False)
    mean = cho_solve_banded((L, True), h, check_finite=False)
    obj = const + 2 * float(np.log(L[0]).sum()) - float(h @ mean)
    values = observed.copy()
    mask = ids >= 0
    values[mask] = mean[ids[mask]]
    return values, _selected(L), obj


def _sensor_update(view, z, iz, cov, R):
    """Expected full sensor residual covariance, including missing channels.

    Missing sensor errors are integrated conditional on observed sensor
    residuals under the previous covariance. They are not input samples.
    """
    q = z.shape[1]
    result = np.zeros((q, q))
    total = 0
    for rows, cols in _patterns(view):
        target = view[np.ix_(rows, cols)] - z[np.ix_(rows, cols)]
        ids = iz[np.ix_(rows, cols)]
        G = _gram(target, target, ids, ids, cov)
        A = np.linalg.solve(R[np.ix_(cols, cols)], R[cols, :]).T
        P = R - A @ R[cols, :]
        result += A @ G @ A.T + len(rows) * P
        total += len(rows)
    return _positive(result / total) if total else None


def _adapt(values, ids, cov, a, b, d, F, Q, Ra, Rb):
    """Likelihood M-step on exact conditional sufficient statistics.

    A fixed independently initialized first-state prior is retained. Update
    arbitrary stable transition, innovation covariance and sensor covariances.
    """
    z = values[:, d:]
    iz = ids[:, d:]
    X = _gram(z[:-1], z[:-1], iz[:-1], iz[:-1], cov)
    Y = _gram(z[1:], z[1:], iz[1:], iz[1:], cov)
    C = _gram(z[1:], z[:-1], iz[1:], iz[:-1], cov)
    try:
        f = np.linalg.solve(X, C.T).T
        q = _positive((Y - f @ C.T - C @ f.T + f @ X @ f.T) / (len(z) - 1))
        ra = _sensor_update(a, z, iz, cov, Ra)
        rb = _sensor_update(b, z, iz, cov, Rb)
    except np.linalg.LinAlgError:
        return None
    if q is None or ra is None or rb is None or not _stable(f):
        return None
    return f, q, ra, rb


def _moments(values, ids, S, p, d):
    n, D = values.shape
    rows = np.arange(p + 1, n)
    terms = [(0, j) for j in range(d)] + [
        (k, u) for k in range(1, p + 1) for u in range(D)
    ]

    def design(arr, s):
        return np.column_stack([arr[rows - k - s, u] for k, u in terms])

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


def _mstep(mom, p, d, q, prior):
    g00, g01, g11, mu0, mu1, n = mom
    D = d + q
    params = []
    for j in range(d):
        cols = [j, *range(d, d + p * D)]
        G00, G01, G11 = [g[np.ix_(cols, cols)] for g in (g00, g01, g11)]
        mandatory = [1, *[2 + k * D + u for k in range(p) for u in range(d, D)]]
        phys = [2 + k * D + u for k in range(p) for u in range(d)]
        penalty = np.full(2 + p * D, np.log(n))
        penalty[phys] += 2 * np.log(max(2, p * (d - 1)))
        penalty[mandatory] = 0.0
        previous = [i for i in phys if prior[j][0][i - 1] != 0.0]

        def transformed(rho, G00=G00, G01=G01, G11=G11, cols=cols):
            M = G00 - rho * (G01 + G01.T) + rho * rho * G11
            means = (mu0 - rho * mu1)[cols]
            G = np.zeros((2 + p * D, 2 + p * D))
            sel = np.r_[0, np.arange(2, 2 + p * D)]
            G[np.ix_(sel, sel)] = M
            G[1, 1] = n
            G[1, sel] = G[sel, 1] = means
            return G

        options = []
        for rho in (-0.7, -0.35, 0.0, 0.35, 0.7):
            G = transformed(rho)
            for init in ([], previous):
                fit = _support(G, n, mandatory, phys, penalty, init)
                if fit is not None:
                    score, selected, beta, rss = fit
                    options.append(
                        (score + bool(rho) * np.log(n), rho, selected, beta, rss)
                    )
        if not options:
            return None
        best = min(options, key=lambda item: item[0])
        # Continuous AR profile conditioned on the chosen sparse support.
        # Selection still uses exact expected objective, no tuning to labels.
        selected = best[2]

        def profile(rho, transformed=transformed, selected=selected, penalty=penalty):
            fit = _solve(transformed(rho), selected)
            if fit is None:
                return np.inf, None, None
            rss, beta, _ = fit
            return (
                n * np.log(rss / n) + sum(penalty[selected]) + bool(rho) * np.log(n),
                beta,
                rss,
            )

        opt = minimize_scalar(
            lambda rho: profile(rho)[0],
            bounds=(-0.9, 0.9),
            method="bounded",
            options={"xatol": 0.01},
        )
        if opt.success:
            score, beta, rss = profile(float(opt.x))
            if score < best[0]:
                best = score, float(opt.x), selected, beta, rss
        _, rho, selected, beta, rss = best
        coef = np.zeros(1 + p * D)
        coef[np.asarray(selected) - 1] = beta
        params.append((coef, rho, max(rss / n, 1e-9)))
    companion = np.zeros((d * p, d * p))
    for j, (coef, _, _) in enumerate(params):
        for k in range(p):
            companion[j, k * d : (k + 1) * d] = coef[1 + k * D : 1 + k * D + d]
    if p > 1:
        companion[d:, :-d] = np.eye(d * (p - 1))
    return params if np.max(np.abs(np.linalg.eigvals(companion))) < 0.995 else None


def _edges(params, p, d, q):
    return frozenset(
        (u, j, k + 1)
        for j, (coef, _, _) in enumerate(params)
        for k in range(p)
        for u in range(d)
        if u != j and coef[1 + k * (d + q) + u] != 0.0
    )


def _baseline(actual, proxy, ticks, order):
    d = actual.shape[1]
    h = _lag_views(np.column_stack([actual, proxy]), ticks, 1.0, order + 2)
    anchor = frozenset(e for e in _clock_innovations(h, order) if max(e[0], e[1]) < d)
    dense = set()
    for j in range(d):
        fit = _dense(h, order, j)
        dense.update(
            e for e in (fit[0] if fit is not None else anchor) if e[0] < d and e[1] == j
        )
    return anchor, frozenset(dense)


def _fuse(a, b, Ra, Rb):
    """Same-info generalized least-squares proxy at each measured clock tick."""
    n, q = a.shape
    r = np.full((n, q), np.nan)
    for t in range(n):
        precision = np.zeros((q, q))
        rhs = np.zeros(q)
        for v, R in ((a[t], Ra), (b[t], Rb)):
            cols = np.flatnonzero(np.isfinite(v))
            if len(cols):
                inv = np.linalg.inv(R[np.ix_(cols, cols)])
                precision[np.ix_(cols, cols)] += inv
                rhs[cols] += inv @ v[cols]
        cols = np.flatnonzero(np.diag(precision) > 0.0)
        if len(cols):
            r[t, cols] = np.linalg.solve(precision[np.ix_(cols, cols)], rhs[cols])
    return r


def _rank(actual, a, b, ticks, p, adapt_calibration):
    n = int(ticks[-1] - ticks[0] + 1)
    d, q = actual.shape[1], a.shape[1]
    if n > min(1800, 3 * len(ticks)) or n < 250:
        return AdaptiveStates(frozenset(), "joint_grid_scope_limit")
    moment = _calibrate(a, b, ticks)
    if moment is None:
        anchor, dense = _baseline(actual, _mean_proxy(a, b), ticks, p)
        return AdaptiveStates(
            anchor, "vector_calibration_unresolved", dense, dense, anchor
        )
    ac, bc, S, F, Q, Ra, Rb = moment
    grid = ticks - ticks[0]
    ae = np.full((n, q), np.nan)
    be = ae.copy()
    ae[grid], be[grid] = ac, bc
    fuse = _fuse(ac, bc, Ra, Rb)
    anchor, dense = _baseline(actual, fuse, ticks, p)
    latent = np.full((n, q), np.nan)
    latent_ids = np.arange(n * q).reshape(n, q)
    try:
        smooth, _, _ = _posterior(
            latent, latent_ids, ae, be, S, F, Q, Ra, Rb, [], p, 0, latent_only=True
        )
        _, sdense = _baseline(actual, smooth[grid], ticks, p)
    except (ValueError, np.linalg.LinAlgError, FloatingPointError):
        return AdaptiveStates(anchor, "vector_prior_unresolved", dense, dense, anchor)
    center = np.nanmean(actual, axis=0)
    scale = np.nanstd(actual, axis=0)
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1e-10):
        return AdaptiveStates(
            anchor, "physical_state_scale_unresolved", dense, sdense, anchor
        )
    D = d + q
    observed = np.full((n, D), np.nan)
    observed[grid, :d] = (actual - center) / scale
    missing = tuple(map(int, np.sum(~np.isfinite(observed[:, :d]), axis=0)))
    ids = np.full((n, D), -1, dtype=int)
    unknown = ~np.isfinite(observed)
    ids[unknown] = np.arange(unknown.sum())
    params = []
    for j in range(d):
        coef = np.zeros(1 + p * D)
        coef[1 + j] = 0.2
        params.append((coef, 0.0, 1.0))
    candidates = []
    updates = 0
    for iteration in range(8):
        try:
            values, cov, obj = _posterior(
                observed, ids, ae, be, S, F, Q, Ra, Rb, params, p, d
            )
            if not np.isfinite(obj):
                break
        except (ValueError, np.linalg.LinAlgError, FloatingPointError):
            break
        graph = _edges(params, p, d, q)
        k = sum(
            int(np.count_nonzero(beta)) + int(bool(rho)) + 1 for beta, rho, _ in params
        )
        score = float(
            obj + k * np.log(n) + 2 * len(graph) * np.log(max(2, p * (d - 1)))
        )
        if iteration:
            candidates.append((score, graph))
        if iteration == 7:
            break
        update = _mstep(_moments(values, ids, cov, p, d), p, d, q, params)
        if update is None:
            break
        if adapt_calibration:
            fitted = _adapt(values, ids, cov, ae, be, d, F, Q, Ra, Rb)
            if fitted is not None:
                F, Q, Ra, Rb = fitted
                updates += 1
        params = update
    if not candidates:
        return AdaptiveStates(
            anchor,
            "adaptive_joint_fit_unresolved",
            dense,
            sdense,
            anchor,
            missing_physical=missing,
        )
    best_score, best = min(candidates, key=lambda item: item[0])
    # A marginal-score proximity warning, not a confidence interval or proof.
    nearby = [g for s, g in candidates if s <= best_score + 2.0]
    stable = frozenset.intersection(*nearby)
    disputed = frozenset.union(*nearby) - stable
    return AdaptiveStates(
        best,
        "conditional_joint_adaptive_hypotheses_only",
        dense,
        sdense,
        anchor,
        stable,
        disputed,
        tuple(dict.fromkeys(g for _, g in candidates)),
        tuple((round(s, 8), len(g)) for s, g in candidates),
        missing,
        calibration_updates=updates,
    )


def joint_adaptive_hypotheses(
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
    order=3,
    adapt_calibration=True,
):
    """Research hypotheses under *independently justified* stationary Gaussian
    shared-state and observation contracts. Up to two calibrated driver units.
    Correlated latent innovations and same-family white errors are permitted.
    Clock alignment, cross-family independence and matching unit/identity maps
    are necessary external premises, not inferred or authenticated here.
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
            return AdaptiveStates(
                base, "unresolved_calibrated_state", derived_counts=derived
            )
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return AdaptiveStates(frozenset(), "invalid_observed_scope")
        actual = x

    def fallback(reason):
        return AdaptiveStates(base, reason, derived_counts=derived)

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
        or not 250 <= len(actual) <= 1800
        or not 2 <= actual.shape[1] <= 5
        or not 1 <= order <= 6
    ):
        return fallback("joint_grid_scope_limit")
    try:
        a, b = (np.asarray(v, dtype=float) for v in (view_a, view_b))
        if a.ndim == 1:
            a = a[:, None]
        if b.ndim == 1:
            b = b[:, None]
        if (
            a.ndim != 2
            or b.ndim != 2
            or a.shape[1] != b.shape[1]
            or not 1 <= a.shape[1] <= 2
        ):
            return fallback("one_or_two_matching_driver_units_required")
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
            return np.column_stack(
                [_aligned(v[:, j], tv, ticks) for j in range(v.shape[1])]
            )

        a, b = align(a, view_a_timestamps), align(b, view_b_timestamps)
    except (ValueError, TypeError, IndexError):
        return fallback("invalid_replicate_clock_or_shape")
    if (
        not all(np.isfinite(v).all() for v in (actual, a, b))
        or not np.all(np.diff(ticks) == 1)
    ) and noninformative_missingness is not True:
        return fallback("missingness_contract_not_established")
    try:
        r = _rank(actual, a, b, ticks, order, adapt_calibration)
    except (ValueError, np.linalg.LinAlgError, FloatingPointError):
        return fallback("vector_joint_fit_unresolved")
    if r.status == "joint_grid_scope_limit":
        return fallback(r.status)
    return AdaptiveStates(
        r.edge_lags,
        r.status,
        r.fused_dense,
        r.smoothed_dense,
        r.fused_innovations,
        r.stable_hypothesis,
        r.disputed_hypothesis,
        r.candidates,
        r.scores,
        r.missing_physical,
        derived,
        r.calibration_updates,
    )
