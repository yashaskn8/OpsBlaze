"""Joint conditional Gaussian state estimation on exact clocks; research only."""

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
from scripts.genesis24_temporal_corrected import _indices, _mean_proxy, _noise


@dataclass(frozen=True)
class LatentEM:
    edge_lags: frozenset
    status: str
    competing_edge_lags: tuple = ()
    scores: tuple = ()
    latent_parameters: tuple = ()
    derived_counts: tuple = ()


def _selected_inverse(L):
    """Selected covariance entries of a positive-definite banded precision."""
    width, n = L.shape[0] - 1, L.shape[1]
    z = np.zeros_like(L)
    for i in range(n - 1, -1, -1):
        end = min(n, i + width + 1)
        indices = np.arange(i + 1, end)
        w = L[1 : end - i, i] / L[0, i]
        for j in indices:
            z[j - i, i] = -w @ z[np.abs(indices - j), np.minimum(indices, j)]
        z[0, i] = 1.0 / L[0, i] ** 2 - w @ z[1 : end - i, i]
    return z


def _cov(z, u, v):
    return z[np.abs(u - v), np.minimum(u, v)]


def _calibrate(a, b, ticks):
    va = _noise(a[:, None], b[:, None])
    if va is None:
        return None
    sa, sb = map(float, va[0])
    both = np.isfinite(a) & np.isfinite(b)
    if both.sum() < 96:
        return None
    ma = float(np.mean(a[both]))
    mb = float(np.mean(b[both]))
    ac = a - ma
    bc = b - mb
    c = float(np.mean(ac[both] * bc[both]))
    if c <= 1.0e-8:
        return None
    ia = _indices(ticks, 1)[1]
    corners = np.flatnonzero(ia >= 0)
    past = ia[corners]
    m1 = np.isfinite(ac[corners]) & np.isfinite(bc[past])
    m2 = np.isfinite(bc[corners]) & np.isfinite(ac[past])
    if min(m1.sum(), m2.sum()) < 64:
        return None
    p = float(
        (
            np.mean(ac[corners[m1]] * bc[past[m1]])
            + np.mean(bc[corners[m2]] * ac[past[m2]])
        )
        / (2 * c)
    )
    if not np.isfinite(p) or abs(p) > 0.95:
        return None
    return ac, bc, c, p, sa, sb


def _prior(a, b, ticks, band, variance, phi, va, vb):
    """Stationary AR prior using actual tick gaps, plus independent observations."""
    n = len(ticks)
    Q = np.zeros((band + 1, n))
    r = np.zeros(n)
    Q[0, 0] = 1.0 / variance
    f = phi ** np.diff(ticks)
    q = variance * (1.0 - f * f)
    Q[0, :-1] += f * f / q
    Q[0, 1:] += 1.0 / q
    Q[1, :-1] -= f / q
    for sensor, noise in [(a, va), (b, vb)]:
        ok = np.isfinite(sensor)
        Q[0, ok] += 1.0 / noise
        r[ok] += sensor[ok] / noise
    return Q, r


def _posterior(Q0, r0, equations, params, *, covariance):
    """Joint posterior given proxy measurements and the visible-equation rows."""
    Q = Q0.copy()
    r = r0.copy()
    penalty = 0.0
    for eq, (beta, c, rho, sigma) in zip(equations, params, strict=True):
        y, yp, A, B, idx = eq
        X = np.column_stack([np.ones(len(y)), A - rho * B])
        residual = y - rho * yp - X @ beta
        w = np.r_[c, 0.0] - rho * np.r_[0.0, c]
        penalty += len(y) * np.log(sigma) + float(residual @ residual) / sigma
        for j, v in enumerate(w):
            if not v:
                continue
            ij = idx[:, j]
            np.add.at(r, ij, v * residual / sigma)
            for k in range(j, len(w)):
                if not w[k]:
                    continue
                ik = idx[:, k]
                np.add.at(Q, (np.abs(ij - ik), np.minimum(ij, ik)), v * w[k] / sigma)
    L = cholesky_banded(Q, lower=True, check_finite=False)
    mean = cho_solve_banded((L, True), r, check_finite=False)
    obj = float(penalty + 2 * np.log(L[0]).sum() - r @ mean)
    return mean, _selected_inverse(L) if covariance else None, obj


def _mstep(eq, mean, cov, order):
    y, yp, A, B, idx = eq
    z0 = mean[idx[:, :order]]
    z1 = mean[idx[:, 1:]]
    # Build expected Gram of the latent-regressor error, including adjacent
    # transformed lags. All blocks reuse the same actual clock indices.
    M = np.zeros((order + 1, order + 1))
    for j in range(order + 1):
        for k in range(j, order + 1):
            M[j, k] = M[k, j] = np.sum(_cov(cov, idx[:, j], idx[:, k]))
    options = []
    for rho in (-0.8, -0.6, -0.4, -0.2, 0.0, 0.2, 0.4, 0.6, 0.8):
        X = np.column_stack([np.ones(len(y)), A - rho * B, z0 - rho * z1])
        target = y - rho * yp
        C = M[:-1, :-1] - rho * (M[1:, :-1] + M[:-1, 1:]) + rho * rho * M[1:, 1:]
        G = X.T @ X
        G[-order:, -order:] += C
        if np.linalg.cond(G) > 1.0e9:
            continue
        coef = np.linalg.solve(G, X.T @ target)
        if abs(coef[1]) >= 0.99:
            continue
        beta = coef[:-order]
        c = coef[-order:]
        err = target - X @ coef
        sigma = max(float((err @ err + c @ C @ c) / len(y)), 1.0e-10)
        obj = len(y) * np.log(sigma) + bool(rho) * np.log(len(y))
        options.append((obj, (beta, c, rho, sigma)))
    return min(options, key=lambda p: p[0])[1] if options else None


def _equations(h, idx, all_rows, g, d, order):
    result = []
    for j in range(d):
        rows = all_rows[j]
        cols = sorted((u, k) for u, v, k in g if v == j)
        y = h[0][rows, j]
        yp = h[1][rows, j]
        a = np.column_stack([h[1][rows, j], *[h[k][rows, u] for u, k in cols]])
        b = np.column_stack([h[2][rows, j], *[h[k + 1][rows, u] for u, k in cols]])
        result.append(
            (y, yp, a, b, np.column_stack([idx[k][rows] for k in range(1, order + 2)]))
        )
    return result


def _fit(Q, r, eq, order, mean, cov):
    params = [_mstep(e, mean, cov, order) for e in eq]
    if any(p is None for p in params):
        return None
    best = None
    old = None
    for iteration in range(6):
        try:
            mu, S, obj = _posterior(Q, r, eq, params, covariance=True)
        except (ValueError, np.linalg.LinAlgError):
            return None
        if not np.isfinite(obj):
            return None
        if best is None or obj < best[0]:
            best = (obj, tuple(params))
        update = [_mstep(e, mu, S, order) for e in eq]
        if any(p is None for p in update):
            break
        if old is not None and iteration > 0 and abs(obj - old) < 0.02:
            break
        old = obj
        params = update
    return best


def _rank(actual, a, b, ticks, order):
    dim = actual.shape[1]
    mean_series = np.column_stack([actual, _mean_proxy(a[:, None], b[:, None])])
    hmean = _lag_views(mean_series, ticks, 1.0, order + 2)
    anchor = frozenset(
        e for e in _clock_innovations(hmean, order) if max(e[0], e[1]) < dim
    )
    dense = set()
    for j in range(dim):
        local = _dense(hmean, order, j)
        if local is None:
            dense.update(e for e in anchor if e[1] == j)
        else:
            graph, available, _ = local
            dense.update(e for e in graph if e[0] < dim)
            dense.update(e for e in anchor if e[1] == j and e[0] not in available)
    dense = frozenset(dense)
    choices = list(dict.fromkeys([anchor, dense, anchor | dense, anchor & dense]))
    calibrated = _calibrate(a, b, ticks)
    if calibrated is None or len(choices) < 2:
        return LatentEM(
            anchor, "latent_calibration_or_support_unresolved", tuple(choices)
        )
    ac, bc, var, phi, va, vb = calibrated
    idx = _indices(ticks, order + 1)
    # Shared comparison rows across all candidate supports; all allowed
    # nuisance lags must have actual clock endpoints. Proxy readings may be
    # missing under the externally declared noninformative acquisition law.
    scale = np.nanstd(actual, axis=0)
    center = np.nanmean(actual, axis=0)
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1.0e-10):
        return LatentEM(
            anchor, "latent_calibration_or_support_unresolved", tuple(choices)
        )
    h = _lag_views((actual - center) / scale, ticks, 1.0, order + 2)
    common = np.all(np.column_stack([idx[k] >= 0 for k in range(1, order + 2)]), axis=1)
    rows = []
    for j in range(dim):
        mask = common & np.isfinite(
            np.column_stack([h[k][:, j] for k in range(3)])
        ).all(axis=1)
        parents = {(u, k) for g in choices for u, v, k in g if v == j}
        for u, k in parents:
            mask &= np.isfinite(h[k][:, u]) & np.isfinite(h[k + 1][:, u])
        ix = np.flatnonzero(mask)
        if len(ix) < max(96, 10 * (len(parents) + order + 2)):
            return LatentEM(anchor, "latent_local_windows_insufficient", tuple(choices))
        rows.append(ix)
    Q, r = _prior(ac, bc, ticks, order + 1, var, phi, va, vb)
    try:
        L = cholesky_banded(Q, lower=True, check_finite=False)
        mean = cho_solve_banded((L, True), r, check_finite=False)
        cov = _selected_inverse(L)
    except (ValueError, np.linalg.LinAlgError):
        return LatentEM(anchor, "latent_precision_unresolved", tuple(choices))
    results = []
    n_total = sum(map(len, rows))
    for g in choices:
        eq = _equations(h, idx, rows, g, dim, order)
        fit = _fit(Q, r, eq, order, mean, cov)
        if fit is None:
            continue
        obj, params = fit
        # Same latent driver parameters, prior, observed outcomes, masks and
        # nuisance family. Penalize the extra visible coefficients and AR.
        dof = sum(len(beta) + len(c) + int(bool(rho)) + 1 for beta, c, rho, _ in params)
        score = (
            obj + dof * np.log(n_total) + 2 * len(g) * np.log(max(2, order * (dim - 1)))
        )
        results.append((float(score), g))
    if not results or not any(g == anchor for _, g in results):
        return LatentEM(anchor, "latent_joint_fit_unresolved", tuple(choices))
    results.sort(key=lambda r: r[0])
    ref = next(s for s, g in results if g == anchor)
    best, g = results[0]
    if ref - best <= 2 * np.log(max(2, len(choices))):
        g = anchor
    return LatentEM(
        g,
        "conditional_joint_gaussian_hypotheses_only",
        tuple(q for _, q in results),
        tuple((float(s - ref), len(q)) for s, q in results),
        tuple(map(float, [var, phi, va, vb])),
    )


def latent_em_hypotheses(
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
    """Externally declared stationary linear Gaussian driver and error scope.

    Hidden state posterior is a conditional model, not an observed source.
    Requires a single shared AR(1) driver and independently calibrated same-unit
    replicate errors; neither the declarations nor likelihood authenticate it.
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
        baseline = hierarchical_hypotheses(x, raw, channel, **kw)
        base = baseline.edge_lags
        if p.state == "observed_only":
            return LatentEM(base, "unresolved_calibrated_state", derived_counts=derived)
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return LatentEM(frozenset(), "invalid_observed_scope")
        actual = x

    def missing(reason):
        return LatentEM(base, reason, derived_counts=derived)

    if not all(
        v is True
        for v in [
            replicate_scope_verified,
            state_scope_verified,
            white_errors_verified,
            gaussian_ar_scope_verified,
        ]
    ):
        return missing("joint_gaussian_scope_not_established")
    if len(x) < 250 or len(x) > 2000 or x.shape[1] > 8:
        return missing("joint_scope_window_limit")
    try:
        a, b = (
            np.asarray(v, dtype=float).reshape(-1)
            if np.asarray(v).ndim == 1
            or np.asarray(v).ndim == 2
            and np.asarray(v).shape[1] == 1
            else None
            for v in (view_a, view_b)
        )
        if a is None or b is None:
            return missing("single_replicate_driver_required")
        times = (
            np.arange(len(x)) * sample_period
            if timestamps is None
            else np.asarray(timestamps, dtype=float)
        )
        ticks = _clock(times, len(x), sample_period, times[0])

        def clock(v, m):
            if v is None:
                if m != len(ticks):
                    raise ValueError("replicate clock")
                return ticks
            return _clock(v, m, sample_period, times[0])

        ta = clock(view_a_timestamps, len(a))
        tb = clock(view_b_timestamps, len(b))
        a = _aligned(a, ta, ticks)
        b = _aligned(b, tb, ticks)
    except (TypeError, ValueError, IndexError):
        return missing("invalid_replicate_clock_or_shape")
    if (
        not all(np.isfinite(v).all() for v in (actual, a, b))
        or not np.all(np.diff(ticks) == 1)
    ) and noninformative_missingness is not True:
        return missing("missingness_contract_not_established")
    result = _rank(actual, a, b, ticks, order)
    return LatentEM(
        result.edge_lags,
        result.status,
        result.competing_edge_lags,
        result.scores,
        result.latent_parameters,
        derived,
    )
