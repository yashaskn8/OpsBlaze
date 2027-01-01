"""Research-only joint state/recorder/disturbance and lag-support hypotheses.

Compare predictions in the original observed units using finite matched rows.
Parallel lags, physical persistence and recorder zeros can be observationally
equivalent; a compact preferred model does not identify a causal edge.
"""

from dataclasses import dataclass
import numpy as np
from scipy.optimize import minimize_scalar

from scripts.genesis19_temporal import temporal_hypotheses
from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)


@dataclass(frozen=True)
class JointHypothesis:
    edge_lags: frozenset
    status: str
    competing_edge_lags: tuple = ()
    comparison: tuple = ()


def observational_twins(seed=128, n=1024, pole=0.58, weight=0.8, lag=2):
    """Exact observational equivalence of normalized recorder vs genuine delays.

    X=(1-phi L)^-1[(1-phi) S]. Child in recorder-world depends on S
    at k; physical-world X is a real state and child depends on X at k
    and k+1 with opposing weights. Independent disturbances in both worlds.
    """
    rng = np.random.default_rng(seed)
    s, e = rng.normal(size=(2, n))
    x = np.empty(n)
    x[0] = (1 - pole) * s[0]
    for t in range(1, n):
        x[t] = pole * x[t - 1] + (1 - pole) * s[t]
    rec = e[lag + 1 :].copy() + weight * s[1 : n - lag]
    phys = e[lag + 1 :].copy() + weight / (1 - pole) * (
        x[1 : n - lag] - pole * x[: n - lag - 1]
    )
    return (
        np.column_stack([x[lag + 1 :], rec]),
        np.column_stack([x[lag + 1 :], phys]),
        frozenset({(0, 1, lag)}),
        frozenset({(0, 1, lag), (0, 1, lag + 1)}),
    )


def _graph(h, order):
    return _clock_innovations(h, order)


def _dense_zeros(h, order):
    """Transfer numerator zero proposals, not known sensor mechanisms."""
    x = h[0]
    d = x.shape[1]
    z = np.column_stack(h[1 : order + 2])
    mask = np.isfinite(x).all(axis=1) & np.isfinite(z).all(axis=1)
    n = int(mask.sum())
    if n < max(100, 4 * z.shape[1]):
        return []
    a = z[mask]
    a = a - a.mean(0)
    b = x[mask]
    b = b - b.mean(0)
    gram = a.T @ a
    if np.linalg.cond(gram) > 1.0e8:
        return []
    coef = np.linalg.solve(gram, a.T @ b)
    err = b - a @ coef
    var = np.sum(err * err, axis=0) / (n - len(gram) - 1)
    se = np.sqrt(np.maximum(np.diag(np.linalg.inv(gram))[:, None] * var, 1.0e-14))
    t = np.abs(coef) / se
    proposals = {}
    for u in range(d):
        for v in range(d):
            if u == v:
                continue
            for k in range(order):
                i = k * d + u
                j = i + d
                if t[i, v] < 4 or t[j, v] < 3 or abs(coef[i, v]) < 1.0e-12:
                    continue
                pole = -coef[j, v] / coef[i, v]
                if 0.08 <= pole <= 0.94:
                    # Agreement in more than one child increases ranking,
                    # but does not by itself justify an export hypothesis.
                    q = round(float(pole), 2)
                    proposals[u, q] = max(
                        proposals.get((u, q), 0.0), float(min(t[i, v], t[j, v]))
                    )
    return list(sorted(proposals, key=lambda k: proposals[k], reverse=True)[:3])


def _state(h, filters):
    a = [v.copy() for v in h[:-1]]
    for j, phi in filters:
        for k in range(len(a)):
            a[k][:, j] -= phi * h[k + 1][:, j]
    return a


def _loss(a, b, train, test):
    # a = [present state, own previous state, parent lag states].
    # b = one-tick previous version. A memory and rho disturbance are both
    # possible. Profile rho and conditional state weights without gold labels.
    x, y = a[train], b[train]
    mx, my = x.mean(0), y.mean(0)
    x = x - mx
    y = y - my
    aa = x.T @ x
    bb = y.T @ y
    ab = x.T @ y
    ab = ab + ab.T
    n = int(train.sum())

    def fit(rho, own):
        g = aa - rho * ab + rho * rho * bb
        ix = np.arange(1 if own else 2, len(g))
        if not len(ix):
            return g[0, 0], np.zeros(len(g) - 1)
        G = g[np.ix_(ix, ix)]
        if np.linalg.cond(G) > 1.0e8:
            return np.inf, None
        beta = np.zeros(len(g) - 1)
        beta[ix - 1] = np.linalg.solve(G, g[ix, 0])
        if own and abs(beta[0]) >= 0.99:
            return np.inf, None
        return max(float(g[0, 0] - g[0, 1:] @ beta), 1.0e-16), beta

    options = []
    for own in (False, True):
        # Relative model penalties are nested and count own/AR complexity.
        opt = minimize_scalar(
            lambda q, include=own: min(
                fit(q, include)[0], max(1.0, aa[0, 0], bb[0, 0]) * 1.0e8
            ),
            bounds=(-0.94, 0.94),
            method="bounded",
            options={"xatol": 0.025},
        )
        for r in [0.0] + ([float(opt.x)] if opt.success else []):
            rss, beta = fit(r, own)
            if beta is not None and np.isfinite(rss):
                options.append(
                    (
                        n * np.log(max(rss / n, 1.0e-16))
                        + (int(own) + int(bool(r))) * np.log(n),
                        r,
                        beta,
                        int(own) + int(bool(r)),
                    )
                )
    if not options:
        return None
    _, r, beta, nuisance = min(options, key=lambda a: a[0])
    out = (a[test] - mx) - r * (b[test] - my)
    e = out[:, 0] - out[:, 1:] @ beta
    return float(e @ e), nuisance


def joint_hypotheses(x, order=6, timestamps=None, *, sample_period=1.0):
    x = np.asarray(x, dtype=float)
    old = temporal_hypotheses(
        x, order, timestamps=timestamps, sample_period=sample_period
    )
    current = matched_hypotheses(
        x, order, timestamps=timestamps, sample_period=sample_period
    )
    default = (
        old.edge_lags
        if old.status == "observational_hypothesis_only"
        else current.edge_lags
    )
    status = "competing_observational_models_only"
    if not len(x) or old.status not in (
        "observational_hypothesis_only",
        "insufficient_joint_windows",
    ):
        return JointHypothesis(default, old.status)
    if len(x) < 120:
        return JointHypothesis(
            default, status, tuple(dict.fromkeys([default, current.edge_lags]))
        )
    h = _lag_views(x, timestamps, sample_period, order + 3)
    # Existing estimates and independent dense numerator zeros all compete.
    proposals = []
    if old.filter_proposal:
        proposals.append(tuple(old.filter_proposal))
    if current.comparisons:
        j, f, *_ = current.comparisons[0]
        proposals.append((int(j), round(float(f), 3)))
    proposals.extend(_dense_zeros(h, order))
    proposals = list(dict.fromkeys(proposals))
    proposals = [(j, f) for j, f in proposals if 0.05 <= f <= 0.95][:5]
    alternatives = [
        ((), default),
        ((), current.edge_lags),
        ((), frozenset(_graph(h, order))),
    ]
    filters = [((j, f),) for j, f in proposals]
    if len(proposals) > 1:
        first = proposals[0]
        second = next((q for q in proposals[1:] if q[0] != first[0]), None)
        if second:
            filters.append(tuple(sorted([first, second])))
    for f in filters:
        states = _state(h, f)
        reconstructed = _graph(states, order)
        aliases = reconstructed | frozenset(
            (u, v, k + 1)
            for u, v, k in reconstructed
            if k < order and any(j == u for j, _ in f)
        )
        alternatives.extend(
            [(f, default), (f, current.edge_lags), (f, reconstructed), ((), aliases)]
        )

    alternatives = list(dict.fromkeys(alternatives))
    # Keep two alternative lag families in every comparison. A graph
    # supported only through multiple filters remains a hypothesis.
    if len({g for _, g in alternatives}) <= 1:
        return JointHypothesis(default, status, (default,))
    d = x.shape[1]
    folds = np.array_split(np.arange(len(x)), 3)
    costs = np.zeros((len(alternatives), len(folds)))
    rows = np.arange(len(x))
    counts = []
    # Each target is compared on the same rows, same output scaling, same
    # folds, and equal physical/disturbance flexibility. No imputed values.
    for v in range(d):
        all_parents = sorted(
            {(u, k) for _, g in alternatives for u, w, k in g if w == v}
        )
        ok = np.isfinite(np.column_stack([h[k][:, v] for k in range(4)])).all(axis=1)
        for u, k in all_parents:
            ok &= (
                np.isfinite(h[k][:, u])
                & np.isfinite(h[k + 1][:, u])
                & np.isfinite(h[k + 2][:, u])
            )
        n = int(ok.sum())
        counts.append(n)
        if n < max(96, 10 * (len(all_parents) + 2)):
            return JointHypothesis(
                default, status, tuple(dict.fromkeys(g for _, g in alternatives))
            )
        cache = {}
        for model, (f, g) in enumerate(alternatives):
            cols = tuple(sorted((u, k) for u, w, k in g if w == v))
            active_filters = tuple(
                (j, p) for j, p in f if j == v or any(u == j for u, k in cols)
            )
            key = (active_filters, cols)
            if key not in cache:
                inv = dict(active_filters)

                def state(u, k, bound=inv):
                    return (
                        h[k][:, u] - bound[u] * h[k + 1][:, u]
                        if u in bound
                        else h[k][:, u]
                    )

                a = np.column_stack(
                    [state(v, 0), state(v, 1), *[state(u, k) for u, k in cols]]
                )
                b = np.column_stack(
                    [state(v, 1), state(v, 2), *[state(u, k + 1) for u, k in cols]]
                )
                scores = []
                for ix in folds:
                    test = ok & (rows >= ix[0]) & (rows <= ix[-1])
                    train = ok & (
                        (rows < ix[0] - order - 3) | (rows > ix[-1] + order + 3)
                    )
                    nt = int(test.sum())
                    if nt < 20 or train.sum() < max(48, 5 * len(cols)):
                        return JointHypothesis(
                            default,
                            status,
                            tuple(dict.fromkeys(g for _, g in alternatives)),
                        )
                    fit = _loss(a, b, train, test)
                    if fit is None:
                        scores.append(np.inf)
                        continue
                    loss, p = fit
                    scores.append(
                        nt * np.log(max(loss / nt, 1.0e-16))
                        + (
                            (len(cols) + p) * np.log(n)
                            + 2 * len(cols) * np.log(max(2, order * (d - 1)))
                        )
                        / len(folds)
                    )
                cache[key] = np.asarray(scores)
            costs[model] += cache[key]
    # Count each hypothesized recorder pole once per global model, rather
    # than once for every child. All null/filtered alternatives pay lag code length.
    for i, (f, _) in enumerate(alternatives):
        costs[i] += len(f) * (np.log(len(x)) + 2 * np.log(d)) / len(folds)
    total = np.sum(costs, axis=1)
    baseline_ids = [i for i, (_, g) in enumerate(alternatives) if g == default]
    ref = min(baseline_ids, key=lambda i: total[i])
    better = [
        i
        for i, (_, g) in enumerate(alternatives)
        if g != default
        and np.isfinite(total[i])
        and np.all(costs[i] < costs[ref])
        and total[ref] - total[i] > np.log(len(alternatives))
    ]
    rank = sorted(range(len(alternatives)), key=lambda i: total[i])
    choices = tuple(dict.fromkeys(alternatives[i][1] for i in rank))
    if not better:
        return JointHypothesis(default, status, choices)
    winner = min(better, key=lambda i: total[i])
    f, g = alternatives[winner]
    return JointHypothesis(
        g,
        status,
        choices,
        (
            f,
            float(total[ref] - total[winner]),
            tuple(map(float, costs[ref] - costs[winner])),
            tuple(counts),
        ),
    )
