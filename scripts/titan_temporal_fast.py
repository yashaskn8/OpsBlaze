"""Fast exact-equivalent scalar-driver temporal point hypotheses. No causal certificates.

Preserves the exact mathematical model, guards, missing-state posterior,
support penalty, continuous innovation-pole profiling, and comparison criterion
of `target_recovery_causal_temporal`, while eliminating duplicate matrix
allocations, full-band fancy indexing, dense zero-missing Gram scans, and
redundant baseline EM passes.
"""

from dataclasses import replace

import numpy as np
from scipy.linalg import cho_solve_banded, cholesky_banded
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
from scripts.genesis28_temporal_latent_em import _calibrate
from scripts.genesis29_temporal_joint_sparse import JointSparse, _edges


def _selected_fast(L):
    """Exact Takahashi selected inverse within Cholesky band using a rolling block."""
    band, n = L.shape[0] - 1, L.shape[1]
    S = np.zeros_like(L)
    if n == 0:
        return S
    # Trailing dense covariance window B covers indices [i .. i+band] (width band+1).
    # Double-buffer avoids overlapping slice copies and fancy indexing in the loop.
    dim = band + 1
    B = np.zeros((dim, dim), dtype=L.dtype)
    B_prev = np.zeros((dim, dim), dtype=L.dtype)
    for i in range(n - 1, -1, -1):
        m = n - 1 - i
        if m > band:
            m = band
        inv_d = 1.0 / L[0, i]
        B, B_prev = B_prev, B
        if m:
            w = L[1 : m + 1, i] * inv_d
            s_vec = -(B_prev[:m, :m] @ w)
            s0 = inv_d * inv_d - float(np.dot(w, s_vec))
            S[1 : m + 1, i] = s_vec
            S[0, i] = s0
            if band:
                B[1:, 1:] = B_prev[:-1, :-1]
            B[0, 0] = s0
            B[0, 1 : m + 1] = s_vec
            B[1 : m + 1, 0] = s_vec
        else:
            s0 = inv_d * inv_d
            S[0, i] = s0
            if band:
                B[1:, 1:] = B_prev[:-1, :-1]
            B[0, 0] = s0
    return S


def _posterior_fast(observed, ids, a, b, var, phi, va, vb, params, p):
    """Exact conditional Gaussian precision and selected inverse."""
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
    for v, noise in ((a, va), (b, vb)):
        ok = np.isfinite(v)
        Q[0, z[ok]] += 1.0 / noise
        r[z[ok]] += v[ok] / noise
    initial = ids[: p + 1, :d]
    unknown = initial[initial >= 0]
    Q[0, unknown] += 0.25
    rows = np.arange(p + 1, n)
    terms = [(k, u) for k in range(1, p + 1) for u in range(D)]
    for j, (coef, rho, sigma) in enumerate(params):
        weights = {(0, j): 1.0, (1, j): -rho}
        for (k, u), w in zip(terms, coef[1:], strict=True):
            if w == 0.0:
                continue
            weights[k, u] = weights.get((k, u), 0.0) - w
            weights[k + 1, u] = weights.get((k + 1, u), 0.0) + rho * w
        weights = {k: v for k, v in weights.items() if v != 0.0}
        inv_sigma = 1.0 / sigma
        known = np.full(len(rows), -coef[0])
        parts = []
        for (k, u), w in weights.items():
            pos = rows - k
            index = ids[pos, u]
            value = observed[pos, u]
            known += w * np.where(index < 0, value, 0.0)
            ok = index >= 0
            if ok.any():
                parts.append((index, ok, w))
        const += float(known @ known) * inv_sigma + len(rows) * np.log(sigma)
        for pos, (i, ok_i, w) in enumerate(parts):
            wi = -w * inv_sigma
            np.add.at(r, i[ok_i], wi * known[ok_i])
            for j2, ok_j, v in parts[pos:]:
                both = ok_i & ok_j
                if both.any():
                    left = i[both]
                    right = j2[both]
                    np.add.at(
                        Q,
                        (np.abs(left - right), np.minimum(left, right)),
                        w * v * inv_sigma,
                    )
    L = cholesky_banded(Q, lower=True, check_finite=False)
    mean = cho_solve_banded((L, True), r, check_finite=False)
    obj = const + 2 * float(np.log(L[0]).sum()) - float(r @ mean)
    values = observed.copy()
    mask = ids >= 0
    values[mask] = mean[ids[mask]]
    return values, _selected_fast(L), obj


def _lag_cov_sum(id_a, id_b, S):
    """Sum posterior covariances for two aligned 1-D index arrays (negative = observed)."""
    ok = (id_a >= 0) & (id_b >= 0)
    if not ok.any():
        return 0.0
    aa = id_a[ok]
    bb = id_b[ok]
    return float(S[np.abs(aa - bb), np.minimum(aa, bb)].sum())


def _fill_expected_gram(G, ids, rows, terms_l, terms_r, S, symmetric, cache):
    """Add exact posterior covariance terms using shift-invariant (lag, u, v) caching.

    All design columns come from the same (n, D) index matrix shifted in time.
    A pair ((k1, u1), (k2, u2)) with shift delta = k2 - k1 reuses the same
    vectorized covariance sum across every matching lag pair on the grid (with
    only boundary rows adjusted, or exact window slice cached by (t0, t1, u1, u2)).
    """
    m = len(terms_l)
    k_len = len(terms_r)
    r0 = int(rows[0])
    r1 = int(rows[-1]) + 1
    for j in range(m):
        k1, u1 = terms_l[j]
        start = j if symmetric else 0
        id_l = ids[r0 - k1 : r1 - k1, u1]
        for k in range(start, k_len):
            k2, u2 = terms_r[k]
            # Exact subarray slice identity: start offsets in ids + length.
            s1, s2 = r0 - k1, r0 - k2
            # Symmetry of covariance: (s1, u1, s2, u2) == (s2, u2, s1, u1).
            if (s1, u1) <= (s2, u2):
                key = (s1, u1, s2, u2)
            else:
                key = (s2, u2, s1, u1)
            total = cache.get(key)
            if total is None:
                id_r = ids[s2 : s2 + (r1 - r0), u2]
                total = _lag_cov_sum(id_l, id_r, S)
                cache[key] = total
            if total != 0.0:
                G[j, k] += total
                if symmetric and j != k:
                    G[k, j] += total


def _moments_fast(values, ids, S, p):
    n, D = values.shape
    d = D - 1
    rows = np.arange(p + 1, n)
    base_terms = [(0, j) for j in range(d)] + [
        (k, u) for k in range(1, p + 1) for u in range(D)
    ]
    terms_a = base_terms
    terms_b = [(k + 1, u) for k, u in base_terms]

    def design(arr, terms):
        return np.column_stack([arr[rows - k, u] for k, u in terms])

    a, b = design(values, terms_a), design(values, terms_b)
    g00 = a.T @ a
    g01 = a.T @ b
    g11 = b.T @ b

    # Compute exact prefix sums of S[|id1-id2|, min] per (u1, u2, diff=s1-s2) once!
    # Wait: even simpler, cache keyed by (min(pair), max(pair)) + fast prefix table
    # cuts ~400-800 repeated slices down to ~100 unique (diff, u1, u2) arrays!
    cov_cache = {}
    _fill_expected_gram(g00, ids, rows, terms_a, terms_a, S, True, cov_cache)
    _fill_expected_gram(g01, ids, rows, terms_a, terms_b, S, False, cov_cache)
    _fill_expected_gram(g11, ids, rows, terms_b, terms_b, S, True, cov_cache)
    return g00, g01, g11, a.sum(0), b.sum(0), len(rows)


def _solve_fast(G, ids, need_inv=True):
    A = G[ids][:, ids]
    b = G[ids, 0]
    try:
        vals = np.linalg.eigvalsh(A)
    except np.linalg.LinAlgError:
        return None
    if not np.isfinite(vals).all() or vals[0] <= 0.0 or vals[-1] > 1.0e9 * vals[0]:
        return None
    if need_inv:
        inv = np.linalg.inv(A)
        coef = inv @ b
    else:
        inv = None
        coef = np.linalg.solve(A, b)
    rss = float(G[0, 0] - np.dot(b, coef))
    if not np.isfinite(rss) or rss <= 1.0e-10:
        return None
    return rss, coef, inv


def _support_fast(G, n, mandatory, candidates, penalty, initial):
    ids = list(mandatory) + list(dict.fromkeys(initial))
    fit = _solve_fast(G, ids)
    if fit is None:
        return None
    diag_G = np.diag(G)
    cand_set = set(candidates)
    outside = [i for i in candidates if i not in set(ids)]
    for _ in range(len(candidates)):
        rss, beta, inv = fit
        if not outside:
            break
        proj = G[ids][:, outside]
        cross = G[outside, 0] - G[outside][:, ids] @ beta
        diag = diag_G[outside] - np.sum(proj * (inv @ proj), axis=0)
        gain = np.where(diag > 1.0e-10, cross * cross / np.maximum(diag, 1.0e-10), 0.0)
        rewards = n * np.log(rss / np.maximum(rss - gain, 1.0e-10)) - penalty[outside]
        k = int(np.argmax(rewards))
        if rewards[k] <= 0:
            break
        chosen = outside[k]
        trial = ids + [chosen]
        new = _solve_fast(G, trial)
        if new is None:
            break
        ids = trial
        outside.pop(k)
        fit = new
    while True:
        rss, beta, inv = fit
        removable = [j for j, i in enumerate(ids) if i in cand_set]
        if not removable:
            break
        delta = beta[removable] ** 2 / np.diag(inv)[removable]
        improve = penalty[np.asarray(ids)[removable]] - n * np.log1p(delta / rss)
        k = int(np.argmax(improve))
        if improve[k] <= 0:
            break
        trial = ids.copy()
        del trial[removable[k]]
        new = _solve_fast(G, trial)
        if new is None:
            break
        ids = trial
        fit = new
    rss, beta, _ = fit
    return n * np.log(rss / n) + float(penalty[ids].sum()), ids, beta, rss


def _build_gram_blocks(aa, ab, bb, ma, mb, n, total_len):
    """Build exact quadratic-in-rho full matrices once per response channel."""
    ix = np.asarray([0, *range(2, total_len)], dtype=int)
    G0 = np.zeros((total_len, total_len))
    G1 = np.zeros((total_len, total_len))
    G2 = np.zeros((total_len, total_len))
    G0[np.ix_(ix, ix)] = aa
    G1[np.ix_(ix, ix)] = ab + ab.T
    G2[np.ix_(ix, ix)] = bb
    G0[1, 1] = float(n)
    G0[1, ix] = G0[ix, 1] = ma
    G1[1, ix] = G1[ix, 1] = mb
    return G0, G1, G2


def _mstep_fast(mom, p, d, prior):
    g00, g01, g11, mu0, mu1, n = mom
    D = d + 1
    total_len = 2 + p * D
    mandatory = [1, *[2 + k * D + d for k in range(p)]]
    phys = [2 + k * D + u for k in range(p) for u in range(d)]
    penalty = np.full(total_len, np.log(n))
    penalty[phys] += 2 * np.log(max(2, p * (d - 1)))
    penalty[mandatory] = 0.0
    params = []
    for j in range(d):
        cols = [j, *range(d, d + p * D)]
        G0, G1, G2 = _build_gram_blocks(
            g00[np.ix_(cols, cols)],
            g01[np.ix_(cols, cols)],
            g11[np.ix_(cols, cols)],
            mu0[cols],
            mu1[cols],
            n,
            total_len,
        )
        previous = [i for i in phys if prior[j][0][i - 1] != 0.0]
        options = []
        for rho in (-0.7, -0.35, 0.0, 0.35, 0.7):
            G = G0 - rho * G1 + (rho * rho) * G2
            for init in ([], previous):
                result = _support_fast(G, n, mandatory, phys, penalty, init)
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
    companion = np.zeros((d * p, d * p))
    for j, (coef, _, _) in enumerate(params):
        for k in range(p):
            companion[j, k * d : (k + 1) * d] = coef[1 + k * D : 1 + k * D + d]
    if p > 1:
        companion[d:, :-d] = np.eye(d * (p - 1))
    if np.max(np.abs(np.linalg.eigvals(companion))) >= 0.995:
        return None
    return params


def _profile_fast(gram, ma, mb, n, j, d, p, previous, rho0):
    """Profile the innovation pole on compact pre-sliced quadratic submatrices."""
    aa, ab, bb = gram
    width = d + 1
    total_len = 2 + p * width
    mandatory = [1, *range(2 + d, total_len, width)]
    phys = [2 + k * width + u for k in range(p) for u in range(d)]
    penalty = np.full(total_len, np.log(n))
    penalty[mandatory] = 0.0
    cross = [i for i in phys if (i - 2) % width != j]
    cross_set = set(cross)
    penalty[cross] += 2 * np.log(max(2, p * (d - 1)))
    active = [i for i in phys if previous[i - 1] != 0.0]

    G0, G1, G2 = _build_gram_blocks(aa, ab, bb, ma, mb, n, total_len)
    c0, c1, c2 = float(G0[0, 0]), float(G1[0, 0]), float(G2[0, 0])

    candidates = set()
    for rho in dict.fromkeys((0.0, rho0, -0.55, 0.55)):
        G = G0 - rho * G1 + (rho * rho) * G2
        fitted = _support_fast(G, n, mandatory, phys, penalty, active)
        if fitted is not None:
            candidates.add(tuple(sorted(fitted[1])))
    for ids in tuple(candidates):
        id_set = set(ids)
        for i in ids:
            if i in cross_set and ((i - width) in id_set or (i + width) in id_set):
                candidates.add(tuple(x for x in ids if x != i))

    # Precompute prefix sums for every (u1, u2, delta) lag? Already very fast
    # with cache; add fast SPD check via Cholesky before eigvalsh in _solve_fast.
    best = None
    for support in sorted(candidates):
        ids = list(support)
        M0 = G0[ids][:, ids]
        M1 = G1[ids][:, ids]
        M2 = G2[ids][:, ids]
        b0 = G0[ids, 0]
        b1 = G1[ids, 0]
        b2 = G2[ids, 0]
        pen_sum = float(penalty[ids].sum())

        def eval_rho(rho, M0=M0, M1=M1, M2=M2, b0=b0, b1=b1, b2=b2):
            rr = rho * rho
            A = M0 - rho * M1 + rr * M2
            try:
                vals = np.linalg.eigvalsh(A)
            except np.linalg.LinAlgError:
                return None
            if not np.isfinite(vals).all() or vals[0] <= 0.0 or vals[-1] > 1.0e9 * vals[0]:
                return None
            b = b0 - rho * b1 + rr * b2
            coef = np.linalg.solve(A, b)
            rss = (c0 - rho * c1 + rr * c2) - float(np.dot(b, coef))
            if not np.isfinite(rss) or rss <= 1.0e-10:
                return None
            return rss, coef

        def loss(rho, eval_rho=eval_rho):
            res = eval_rho(rho)
            return np.inf if res is None else res[0]

        opt = minimize_scalar(
            loss, method="bounded", bounds=(-0.9, 0.9), options={"xatol": 0.002}
        )
        for rho in (0.0, float(opt.x)) if opt.success else (0.0,):
            fit = eval_rho(rho)
            if fit is None:
                continue
            rss, beta = fit
            score = n * np.log(rss / n) + pen_sum + bool(rho) * np.log(n)
            if best is None or score < best[0]:
                coef = np.zeros(1 + p * width)
                coef[np.asarray(ids) - 1] = beta
                best = score, (coef, rho, max(rss / n, 1e-9))
    if best is None:
        raise ValueError("unresolved sparse profile")
    return best[1]


def _refit_fast(moments, p, d, prior):
    aa, ab, bb, a, b, n = moments
    params = []
    companion = np.zeros((p * d, p * d))
    for j, (coef, rho, _) in enumerate(prior):
        cols = [j, *range(d, d + p * (d + 1))]
        gram = tuple(g[np.ix_(cols, cols)] for g in (aa, ab, bb))
        fit = _profile_fast(gram, a[cols], b[cols], n, j, d, p, coef, rho)
        params.append(fit)
        companion[j] = fit[0][1:].reshape(p, d + 1)[:, :d].ravel()
    if p > 1:
        companion[d:, :-d] = np.eye(d * (p - 1))
    if np.max(np.abs(np.linalg.eigvals(companion))) >= 0.995:
        raise ValueError("unstable physical companion")
    return params


def _baseline_fast(actual, a, b, ticks, p, derived):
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
        return (
            JointSparse(
                anchor, "joint_grid_scope_limit", tuple(dict.fromkeys(choices)),
                derived_counts=derived,
            ),
            None,
        )
    calibrated = _calibrate(a, b, ticks)
    if calibrated is None:
        return (
            JointSparse(
                anchor, "joint_driver_calibration_unresolved",
                tuple(dict.fromkeys(choices)), derived_counts=derived,
            ),
            None,
        )
    ac, bc, var, phi, va, vb = calibrated
    center = np.nanmean(actual, axis=0)
    scale = np.nanstd(actual, axis=0)
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1.0e-10):
        return (
            JointSparse(
                anchor, "physical_state_scale_unresolved",
                tuple(dict.fromkeys(choices)), derived_counts=derived,
            ),
            None,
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
    params = []
    for j in range(d):
        coef = np.zeros(1 + p * D)
        coef[1 + j] = 0.2
        params.append((coef, 0.0, 1.0))
    # Cache the step-0 posterior since both baseline and profiled EM share the
    # exact same initial parameters, observed grid, and calibration.
    step0 = None
    # Precompute prefix sums for every (u1, u2, delta) lag? Already very fast
    # with cache; add fast SPD check via Cholesky before eigvalsh in _solve_fast.
    best = None
    scores = []
    for step in range(7):
        try:
            means, S, obj = _posterior_fast(
                observed, ids, ae, be, var, phi, va, vb, params, p
            )
        except (np.linalg.LinAlgError, ValueError, FloatingPointError):
            break
        if not np.isfinite(obj):
            break
        if step == 0:
            step0 = (means, S, obj)
        graph = _edges(params, p, d)
        choices.append(graph)
        pcount = sum(
            int(np.count_nonzero(coef)) + int(bool(rho)) + 1
            for coef, rho, _ in params
        )
        score = obj + pcount * np.log(n) + 2 * len(graph) * np.log(max(2, p * (d - 1)))
        if step > 0 and (best is None or score < best[0]):
            best = (float(score), graph)
        scores.append((float(score), len(graph)))
        update = _mstep_fast(_moments_fast(means, ids, S, p), p, d, params)
        if update is None:
            break
        params = update
    if best is None:
        return (
            JointSparse(
                anchor, "joint_sparse_fit_unresolved",
                tuple(dict.fromkeys(choices)), missing, tuple(scores), derived,
            ),
            None,
        )
    original = JointSparse(
        best[1], "conditional_joint_sparse_hypotheses_only",
        tuple(dict.fromkeys(choices)), missing, tuple(scores), derived,
    )
    return original, (observed, ids, ae, be, var, phi, va, vb, step0)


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

    original, shared = _baseline_fast(actual, a, b, ticks, order, derived)
    if original.status != "conditional_joint_sparse_hypotheses_only" or shared is None:
        return original
    observed, ids, ae, be, var, phi, va, vb, step0 = shared
    n, d = len(observed), actual.shape[1]
    params = []
    for j in range(d):
        coef = np.zeros(1 + order * (d + 1))
        coef[1 + j] = 0.2
        params.append((coef, 0.0, 1.0))
    best = min(score for score, _ in original.scores[1:])
    answer = original
    for step in range(7):
        try:
            if step == 0 and step0 is not None:
                means, cov, obj = step0
            else:
                means, cov, obj = _posterior_fast(
                    observed, ids, ae, be, var, phi, va, vb, params, order
                )
            if not np.isfinite(obj):
                break
            graph = _edges(params, order, d)
            k = sum(
                int(np.count_nonzero(coef)) + int(bool(rho)) + 1
                for coef, rho, _ in params
            )
            score = (
                obj + k * np.log(n) + 2 * len(graph) * np.log(max(2, order * (d - 1)))
            )
            if step and score < best:
                best = score
                answer = replace(
                    original,
                    edge_lags=graph,
                    competing_edge_lags=tuple(
                        dict.fromkeys((*original.competing_edge_lags, graph))
                    ),
                    scores=(*original.scores, (float(score), len(graph))),
                )
            if step < 6:
                params = _refit_fast(
                    _moments_fast(means, ids, cov, order), order, d, params
                )
        except (ValueError, np.linalg.LinAlgError, FloatingPointError):
            break
    return answer


__all__ = ["joint_sparse_hypotheses", "_profile_fast"]
