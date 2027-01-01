"""Offline profile likelihood for propagation, persistent innovations and sensor memory.

The lag graph returned here describes a fitted observational model. A simpler
factorization of an observed transfer polynomial is not causal identification.
Nothing in this module dispatches to operations or certifies a causal claim.
"""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from scripts.genesis18_innovation import innovations


@dataclass(frozen=True)
class EquationProfile:
    target: int
    state_memory: float
    disturbance_memory: float
    used_for_graph: bool


@dataclass(frozen=True)
class TemporalProfile:
    edge_lags: frozenset
    status: str
    valid_windows: int
    filter_proposal: tuple | None = None
    criterion_margin: float | None = None
    candidate_equations: tuple = ()


def _prepare(data, order, timestamps, period):
    x = np.asarray(data, dtype=float)
    if (
        x.ndim != 2
        or not 2 <= x.shape[1] <= 16
        or not isinstance(order, (int, np.integer))
        or not 1 <= order <= 12
    ):
        raise ValueError("expected 2-16 series and 1-12 lags")
    if x.shape[0] > 20000:
        raise ValueError("offline window exceeds 20000 observations")
    if not np.isfinite(period) or period <= 0:
        raise ValueError("sample_period must be finite and positive")
    span = max(order + 2, 3)
    t = np.arange(span, len(x))
    block = np.column_stack([x[t - k] for k in range(span + 1)])
    ok = np.isfinite(block).all(axis=1)
    if timestamps is not None:
        stamps = np.asarray(timestamps, dtype=float)
        if stamps.shape != (len(x),) or not np.isfinite(stamps).all():
            raise ValueError("timestamps must be one finite value per row")
        delta = np.diff(stamps)
        if (delta <= 0).any():
            raise ValueError("timestamps must increase")
        for k in range(span):
            ok &= np.isclose(delta[t - k - 1], period, rtol=1e-8, atol=0.0)
    return x.shape[1], block[ok]


def _sparse(gram, xy, yy, n, penalty):
    """Forward partial-RSS search with an exact backward elimination after each fit."""
    active = []
    p = len(xy)
    for _ in range(min(p, 12)):
        if active:
            fit = gram[np.ix_(active, active)]
            proj = np.linalg.solve(fit, gram[active])
            var = np.diag(gram) - np.einsum("ij,ij->j", gram[active], proj)
            residual = xy - xy[active] @ proj
            rss = yy - xy[active] @ np.linalg.solve(fit, xy[active])
        else:
            var, residual, rss = np.diag(gram), xy, yy
        gains = np.where(var > 1e-9, residual**2 / np.maximum(var, 1e-9), 0.0)
        gains[active] = 0.0
        gains[~np.isfinite(penalty)] = 0.0
        j = int(np.argmax(gains))
        if n * np.log(max(rss, 1e-12) / max(rss - gains[j], 1e-12)) <= penalty[j]:
            break
        active.append(j)
    while active:
        G = gram[np.ix_(active, active)]
        inv = np.linalg.inv(G)
        coef = inv @ xy[active]
        rss = max(1e-12, yy - coef @ xy[active])
        cost = n * np.log1p(coef**2 / (np.diag(inv) * rss)) - penalty[active]
        if min(cost) >= 0:
            break
        del active[int(cost.argmin())]
    if not active:
        rss = max(yy, 1e-12)
    state = float(coef[active.index(0)]) if 0 in active else 0.0
    return active, n * np.log(rss / n) + sum(penalty[active]), state


def temporal_hypotheses(x, order=6, timestamps=None, *, sample_period=1.0):
    """Fit a finite candidate family on identical observed windows.

    State x_j may depend on its history and lagged peer states; its error can
    itself have memory rho_j. Observed y_j may additionally satisfy
    (1 - f_j L)y_j = x_j. Profile f=0 against single filtered-node proposals.
    The independent conditional residual score omits cross-channel covariance;
    hidden common causes and direction are not identified by this comparison.
    """
    d, block = _prepare(x, order, timestamps, sample_period)
    n = len(block)
    if n < max(100, 3 * block.shape[1]):
        return TemporalProfile(frozenset(), "insufficient_joint_windows", n)
    block -= block.mean(axis=0)
    scales = block.std(axis=0)
    if (scales < 1e-9).any():
        return TemporalProfile(frozenset(), "degenerate_observation", n)
    # Constant per-series, not per-lag, scaling preserves the lag polynomial.
    block /= np.tile(scales[:d], block.shape[1] // d)
    G = block.T @ block
    past = G[d:, d:]
    if np.linalg.cond(past) > 1e9:
        return TemporalProfile(frozenset(), "rank_deficient", n)
    dense = np.linalg.solve(past, G[d:, :d])
    noise = (np.diag(G)[:d] - np.sum(G[d:, :d] * dense, axis=0)) / (n - len(past))
    se = np.sqrt(np.maximum(np.diag(np.linalg.inv(past))[:, None] * noise, 1e-16))
    t_scores = np.abs(dense) / se
    poles = []
    for j in range(d):
        # Reduced-form AR poles provide observed candidates; neither source
        # identity nor the simulated filter coefficient is supplied to the fit.
        own = np.arange(j, 3 * d, d)
        roots = {0.0}
        for degree in (1, 2, 3):
            if degree > 1 and t_scores[own[degree - 1], j] < 2:
                continue
            for r in np.roots([1.0, *-dense[own[:degree], j]]):
                if abs(r.imag) < 0.16 and 0.09 < abs(r.real) < 0.96:
                    roots.add(round(float(r.real), 2))
        poles.append(tuple(sorted(roots)))
    external = []
    for j in range(d):
        score = t_scores[: order * d, j]
        eligible = np.flatnonzero(np.arange(order * d) % d != j)
        # Fitted numerator products may cancel. Include marginal signals as
        # well as reduced-form partial coefficients; bound research cost.
        marg = np.abs(G[d : (order + 1) * d, j]) / np.sqrt(
            np.maximum(np.diag(past)[: order * d], 1e-8)
        )
        selected = set(eligible[np.argsort(-score[eligible], kind="stable")[:14]])
        selected.update(eligible[np.argsort(-marg[eligible], kind="stable")[:9]])
        external.append(np.array(sorted(selected), dtype=int))
    logn = np.log(n)

    @lru_cache(maxsize=1024)
    def node(j, sensor, phi, simple=False):
        ids = external[j]
        # Same regressors when the selected sensor is absent from this equation.
        if sensor >= 0 and sensor != j and not np.any(ids % d == sensor):
            return node(j, -1, 0.0, simple)
        own_phi = phi if j == sensor else 0.0
        input_phi = np.r_[own_phi, np.where(ids % d == sensor, phi, 0.0)]
        # Index zero is own-state lag one, not a graph edge.
        ix = np.r_[j, d + j, ids + d]
        input_phi = np.r_[own_phi, input_phi]
        # Repeated position in ix is deliberate: first column target at t,
        # second own state t-1, remaining columns other states at t-k.
        out = None
        for rho in poles[j]:
            coeffs = [np.ones(len(ix)), -(input_phi + rho), input_phi * rho]
            gram = np.zeros((len(ix), len(ix)))
            for a, ca in enumerate(coeffs):
                if np.any(ca):
                    for b in range(a + 1):
                        cb = coeffs[b]
                        if np.any(cb):
                            term = ca[:, None] * G[np.ix_(ix + a * d, ix + b * d)] * cb
                            gram += term if a == b else term + term.T
            penalty = np.full(len(ix) - 1, logn + 2 * np.log(max(2, (d - 1) * order)))
            penalty[0] = np.inf if simple and rho else logn
            active, criterion, memory = _sparse(
                gram[1:, 1:], gram[1:, 0], gram[0, 0], n, penalty
            )
            criterion += logn * bool(rho)
            edges = frozenset(
                (int(ids[k - 1] % d), j, int(ids[k - 1] // d + 1)) for k in active if k
            )
            if out is None or criterion < out[0]:
                out = (criterion, edges, memory, rho)
        return out

    orientations = [(-1, 0.0)]
    for j in range(d):
        # An export-only filter must have observable downstream consequences
        # before its inverse is worth considering; never treat unmeasured
        # consequences as proof of no filter.
        proposed = set(poles[j]) - {0.0}
        # Root candidates from an outgoing transfer numerator supplement noisy
        # own-series denominator roots, especially with near-repeated poles.
        # Multiple true propagation lags can also generate a zero. Such a zero
        # is only a proposal and competes against the unfiltered graph.
        for v in range(d):
            if v == j:
                continue
            b, tval = dense[j::d, v], t_scores[j::d, v]
            for k in range(order):
                if tval[k] < 4 or tval[k + 1] < 3:
                    continue
                seq = b[k : k + 3] / b[k]
                roots = [-seq[1]] if tval[k + 2] < 2 else np.roots(seq)
                for r in roots:
                    if abs(np.imag(r)) < 0.12 and 0.10 < abs(np.real(r)) < 0.94:
                        proposed.add(round(float(np.real(r)), 2))
        for f in sorted(proposed):
            if any(np.max(t_scores[j::d, v]) >= 3 for v in range(d) if v != j):
                orientations.append((j, f))
    best = None
    null_score = None
    for sensor, phi in orientations:
        fitted = [node(j, sensor, phi) for j in range(d)]
        score = sum(a[0] for a in fitted) + (logn + 2 * np.log(d)) * bool(phi)
        if not phi:
            null_score = score
        if best is None or score < best[0]:
            best = (score, sensor, phi, frozenset.union(*(a[1] for a in fitted)))
    score, sensor, phi, edges = best
    # Route only if there is evidence *for additional temporal structure*.
    # Baseline already handles either state memory or AR noise. Do not
    # replace its other equations merely because a flexible sparse fit exists.
    baseline_data = np.asarray(x, dtype=float)
    if timestamps is not None:
        bad = (
            np.flatnonzero(
                ~np.isclose(np.diff(timestamps), sample_period, atol=0.0, rtol=1e-8)
            )
            + 1
        )
        if len(bad):
            baseline_data = baseline_data.copy()
            for k in range(order + 2):
                baseline_data[np.minimum(bad + k, len(x) - 1)] = np.nan
    base_edges = innovations(baseline_data, order=order)
    selected = set()
    equations = []
    for j in range(d):
        complex_score, proposed, memory, rho = node(j, sensor, phi)
        simple_score = node(j, -1, 0.0, True)[0]
        improved = simple_score - complex_score > logn + 2 * np.log(d)
        if phi and (j == sensor or any(u == sensor for u, _, _ in proposed)):
            # Consider equations affected by a network-level filter, but only
            # when the inverse improves the score for this particular target.
            improved |= node(j, -1, 0.0)[0] - complex_score > logn
        equations.append(EquationProfile(j, memory, rho, bool(improved)))
        selected.update(proposed if improved else (e for e in base_edges if e[1] == j))
    return TemporalProfile(
        frozenset(selected),
        "observational_hypothesis_only",
        n,
        (sensor, phi) if phi else None,
        float(null_score - score),
        tuple(equations),
    )
