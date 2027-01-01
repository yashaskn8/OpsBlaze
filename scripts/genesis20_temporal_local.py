"""Optional dense/sparse local-evidence arbiter for incomplete temporal telemetry.

Graph output is a predictive hypothesis. No causal certification, no live actions,
no automatic parameter updates and no assumed instrument-exclusion restriction.
"""

from dataclasses import dataclass
import numpy as np
from scipy.optimize import minimize_scalar
from scripts.genesis18_sparse_delay import screen_pairs
from scripts.genesis20_temporal import _lag_views, matched_hypotheses


@dataclass(frozen=True)
class Arbitration:
    edge_lags: frozenset
    status: str
    evidence: tuple


def _dense(h, order, j):
    """Fully conditional target regression; explicitly show which channels fit.

    Drop an entire weakest lag group only if its absence substantially increases
    sample support and data cannot identify the full fitted design. Do not drop
    individual missing rows and then silently re-index time.
    """
    y = h[0][:, j]
    d = h[0].shape[1]
    allz = np.column_stack(h[1 : order + 1])
    relevance = screen_pairs(allz, y[:, None]).reshape(order, d).max(axis=0)
    chosen = list(range(d))
    while chosen:
        positions = sorted(k * d + u for k in range(order) for u in chosen)
        Z = allz[:, positions]
        finite = np.isfinite(Z).all(axis=1) & np.isfinite(y)
        n = int(finite.sum())
        if n >= max(48, 3 * (len(positions) + 1)):
            a = Z[finite].copy()
            b = y[finite]
            a -= a.mean(0)
            b = b - b.mean()
            G = a.T @ a
            if np.linalg.matrix_rank(G) != len(G) or np.linalg.cond(G) > 1e8:
                return None
            coef = np.linalg.solve(G, a.T @ b)
            rss = float(np.sum((b - a @ coef) ** 2))
            se = np.sqrt(
                np.maximum(np.diag(np.linalg.inv(G)) * rss / (n - len(G) - 1), 1e-16)
            )
            return (
                frozenset(
                    (positions[p] % d, j, positions[p] // d + 1)
                    for p in np.flatnonzero(np.abs(coef) >= 4 * se)
                    if positions[p] % d != j
                ),
                tuple(chosen),
                n,
            )
        drop = []
        for u in chosen:
            if u == j:
                continue
            keep = [p for p in positions if p % d != u]
            m = int((np.isfinite(allz[:, keep]).all(axis=1) & np.isfinite(y)).sum())
            # A weakly associated, sparsely observed sensor is expensive
            # to condition on; do not trade away all strong competing sources.
            drop.append(((m - n) / (1.0 + relevance[u]), -relevance[u], u))
        if not drop:
            return None
        chosen.remove(max(drop)[2])
    return None


def _loss(y, yp, ypp, a, b, train, test):
    """Cross-fitted physical-memory/AR-disturbance nuisance fit (not a posterior)."""
    # Both rival supports include own physical memory. Either can additionally
    # model persistent innovations; an apparent lag must beat that explanation.
    a = np.column_stack([yp, a])
    b = np.column_stack([ypp, b])

    def fit(r, mask):
        Z = a[mask] - r * b[mask]
        T = y[mask] - r * yp[mask]
        m = Z.mean(0)
        tm = T.mean()
        Z = Z - m
        T = T - tm
        beta, _, rank, _ = np.linalg.lstsq(Z, T, rcond=1e-8)
        if rank != Z.shape[1]:
            return np.inf, None, None
        residual = T - Z @ beta
        return float(residual @ residual), beta, tm - m @ beta

    n = int(train.sum())
    opt = minimize_scalar(
        lambda r: fit(r, train)[0],
        bounds=(-0.90, 0.90),
        method="bounded",
        options={"xatol": 0.012},
    )
    roots = [0.0] + ([float(opt.x)] if opt.success else [])
    choices = []
    for r in roots:
        rss, beta, bias = fit(r, train)
        if np.isfinite(rss):
            choices.append(
                (n * np.log(max(rss / n, 1.0e-12)) + bool(r) * np.log(n), r, beta, bias)
            )
    if not choices:
        return None
    _, r, beta, bias = min(choices, key=lambda t: t[0])
    err = y[test] - r * yp[test] - (a[test] - r * b[test]) @ beta - bias
    return err * err


def _contest(h, j, options, order):
    n = len(h[0])
    d = h[0].shape[1]
    all_pairs = sorted({(u, k) for g in options for u, _, k in g})
    y, yp, ypp = (h[k][:, j] for k in range(3))
    mask = np.isfinite(y) & np.isfinite(yp) & np.isfinite(ypp)
    for u, k in all_pairs:
        mask &= np.isfinite(h[k][:, u]) & np.isfinite(h[k + 1][:, u])
    count = int(mask.sum())
    if count < max(96, 10 * (len(all_pairs) + 3)):
        return None
    # Chronological blocks and a finite purge: validation values can never
    # also appear in training windows. Supports were proposed on the series;
    # this checks coefficient transport, not a new independent evaluation.
    sections = np.array_split(np.arange(n), 3)
    errors = {}
    checked = 0
    for ix in sections:
        test = mask & (np.arange(n) >= ix[0]) & (np.arange(n) <= ix[-1])
        train = mask & (
            (np.arange(n) < ix[0] - order - 2) | (np.arange(n) > ix[-1] + order + 2)
        )
        if test.sum() < 16 or train.sum() < max(48, 5 * len(all_pairs)):
            return None
        checked += int(test.sum())
        for g in options:
            cols = sorted(g)
            a = (
                np.column_stack([h[k][:, u] for u, _, k in cols])
                if cols
                else np.empty((n, 0))
            )
            b = (
                np.column_stack([h[k + 1][:, u] for u, _, k in cols])
                if cols
                else np.empty((n, 0))
            )
            e = _loss(y, yp, ypp, a, b, train, test)
            if e is None:
                return None
            errors.setdefault(g, []).append(float(e.sum()))
    # Out-of-block squared innovation + code length of lag locations;
    # same target, eligible observed timestamps, folds and nuisance family.
    cost = {
        g: checked * np.log(max(sum(el) / checked, 1e-12))
        + len(g) * (np.log(checked) + 2 * np.log(max(2, order * (d - 1))))
        for g, el in errors.items()
    }
    return min(options, key=lambda g: cost[g]), cost, count


def arbitrate(x, order=6, timestamps=None, *, sample_period=1.0):
    base = matched_hypotheses(
        x, order, timestamps=timestamps, sample_period=sample_period
    )
    x = np.asarray(x, dtype=float)
    regular = timestamps is None or np.all(
        np.isclose(np.diff(timestamps), sample_period, rtol=1e-8, atol=0)
    )
    if (np.isfinite(x).all() and regular) or not base.edge_lags:
        return Arbitration(base.edge_lags, base.status, ())
    h = _lag_views(x, timestamps, sample_period, order + 2)
    # Do not refit a newly filtered sensor as an unfiltered source. The inverse
    # must be applied at every exact measurement lag used by the two models.
    if base.comparisons:
        j, phi, *_ = base.comparisons[0]
        for k in range(len(h) - 1):
            h[k] = h[k].copy()
            h[k][:, j] -= phi * h[k + 1][:, j]
    current = set(base.edge_lags)
    notes = []
    for v in range(x.shape[1]):
        sparse = frozenset(e for e in base.edge_lags if e[1] == v)
        challenger = _dense(h, order, v)
        if challenger is None:
            continue
        dense, channels, n = challenger
        if dense == sparse:
            continue
        # Never delete an incumbent link merely because the rival could not
        # observe its source; retain excluded sources in all sparse candidates.
        anchor = frozenset(e for e in sparse if e[0] not in channels)
        opts = list(
            dict.fromkeys(
                [sparse, dense | anchor, (sparse & dense) | anchor, sparse | dense]
            )
        )
        proposal = _contest(h, v, opts, order)
        if not proposal:
            continue
        winner, loss, local = proposal
        margin = float(loss[sparse] - loss[winner])
        if winner != sparse and margin > np.log(local):
            current.difference_update(sparse)
            current.update(winner)
            notes.append((v, n, local, round(margin, 3), len(sparse), len(winner)))
    return Arbitration(frozenset(current), base.status, tuple(notes))
