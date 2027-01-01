"""Scoped scalar-driver temporal point hypotheses. No causal certificates.

Keep the frozen J model, guards, missing-state posterior and comparison
criterion. Refit structural lags with continuous innovation autocorrelation.
"""

from dataclasses import replace

import numpy as np
from scipy.optimize import minimize_scalar

from scripts.genesis20_temporal_hierarchy import prepare_paired
from scripts.genesis20_temporal_paired import _aligned, _clock
from scripts.genesis28_temporal_latent_em import _calibrate
from scripts.genesis29_temporal_joint_sparse import (
    _edges,
    _moments,
    _posterior,
    _solve,
    _support,
)
from scripts.genesis29_temporal_joint_sparse import joint_sparse_hypotheses as baseline
from scripts.genesis31_temporal_contract import _grid


def _profile(gram, ma, mb, n, j, d, p, previous, rho0):
    """Profile the innovation pole for each candidate support, including zero."""
    aa, ab, bb = gram
    width = d + 1
    mandatory = [1, *range(2 + d, 2 + p * width, width)]
    phys = [2 + k * width + u for k in range(p) for u in range(d)]
    # The observed J criterion charges the additional graph code length
    # only for cross-channel edges. Use that same distinction during fitting.
    penalty = np.full(2 + p * width, np.log(n))
    penalty[mandatory] = 0.0
    cross = [i for i in phys if (i - 2) % width != j]
    penalty[cross] += 2 * np.log(max(2, p * (d - 1)))
    active = [i for i in phys if previous[i - 1] != 0.0]
    ix = [0, *range(2, len(penalty))]

    def transformed(rho):
        g = np.zeros((len(penalty), len(penalty)))
        g[np.ix_(ix, ix)] = aa - rho * (ab + ab.T) + rho * rho * bb
        g[1, 1] = n
        g[1, ix] = g[ix, 1] = ma - rho * mb
        return g

    candidates = set()
    for rho in dict.fromkeys((0.0, rho0, -0.55, 0.55)):
        fitted = _support(transformed(rho), n, mandatory, phys, penalty, active)
        if fitted is not None:
            candidates.add(tuple(sorted(fitted[1])))
    # Structural lag k with AR noise generates adjacent lag k+1 in the
    # reduced form. A sparse proposal on a coarse pole grid can retain both.
    # Let a continuous pole compete in the model with either term removed.
    for ids in tuple(candidates):
        for i in ids:
            if i in cross and (i - width in ids or i + width in ids):
                candidates.add(tuple(x for x in ids if x != i))

    best = None
    for support in sorted(candidates):
        ids = list(support)

        def loss(rho, ids=ids):
            fit = _solve(transformed(rho), ids)
            return np.inf if fit is None else fit[0]

        opt = minimize_scalar(
            loss, method="bounded", bounds=(-0.9, 0.9), options={"xatol": 0.002}
        )
        for rho in (0.0, float(opt.x)) if opt.success else (0.0,):
            fit = _solve(transformed(rho), ids)
            if fit is None:
                continue
            rss, beta, _ = fit
            score = n * np.log(rss / n) + penalty[ids].sum() + bool(rho) * np.log(n)
            if best is None or score < best[0]:
                coef = np.zeros(1 + p * width)
                coef[np.asarray(ids) - 1] = beta
                best = score, (coef, rho, max(rss / n, 1e-9))
    if best is None:
        raise ValueError("unresolved sparse profile")
    return best[1]


def _refit(moments, p, d, prior):
    aa, ab, bb, a, b, n = moments
    params = []
    companion = np.zeros((p * d, p * d))
    for j, (coef, rho, _) in enumerate(prior):
        cols = [j, *range(d, d + p * (d + 1))]
        gram = tuple(g[np.ix_(cols, cols)] for g in (aa, ab, bb))
        fit = _profile(gram, a[cols], b[cols], n, j, d, p, coef, rho)
        params.append(fit)
        companion[j] = fit[0][1:].reshape(p, d + 1)[:, :d].ravel()
    if p > 1:
        companion[d:, :-d] = np.eye(d * (p - 1))
    if np.max(np.abs(np.linalg.eigvals(companion))) >= 0.995:
        raise ValueError("unstable physical companion")
    return params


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
    order=6,
    **scope,
):
    original = baseline(
        x,
        view_a,
        view_b,
        timestamps,
        view_a_timestamps,
        view_b_timestamps,
        sample_period=sample_period,
        raw=raw,
        channel=channel,
        order=order,
        **scope,
    )
    if original.status != "conditional_joint_sparse_hypotheses_only":
        return original
    actual = np.asarray(x, dtype=float)
    if raw is not None:
        fields = (
            "raw_timestamps",
            "evidence_verified",
            "declared_poles",
            "recurrence_verified",
        )
        prepared = prepare_paired(
            actual,
            raw,
            channel,
            timestamps=timestamps,
            sample_period=sample_period,
            order=order,
            **{k: scope[k] for k in fields if k in scope},
        )
        actual = prepared.values
    anchor = 0.0 if timestamps is None else float(timestamps[0])
    ticks = _clock(timestamps, len(actual), sample_period, anchor)

    def align(view, times):
        values = np.asarray(view, dtype=float).reshape(-1)
        if times is None:
            return values
        return _aligned(
            values, _clock(times, len(values), sample_period, anchor), ticks
        )

    a, b, variance, phi, va, vb = _calibrate(
        align(view_a, view_a_timestamps), align(view_b, view_b_timestamps), ticks
    )
    grid = _grid(
        actual,
        a[:, None],
        b[:, None],
        ticks,
        np.nanmean(actual, axis=0),
        np.nanstd(actual, axis=0),
        0.0,
        0.0,
    )
    observed, ids, ae, be = grid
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
            means, cov, obj = _posterior(
                observed, ids, ae[:, 0], be[:, 0], variance, phi, va, vb, params, order
            )
            if not np.isfinite(obj):
                break
            graph = _edges(params, order, d)
            k = sum(
                np.count_nonzero(coef) + int(bool(rho)) + 1 for coef, rho, _ in params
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
                params = _refit(_moments(means, ids, cov, order), order, d, params)
        except (ValueError, np.linalg.LinAlgError, FloatingPointError):
            break
    return answer
