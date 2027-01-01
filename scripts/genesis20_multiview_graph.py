"""Opt-in replicated-measurement lag hypotheses, not causal identification.

Use synchronized replicate measurements of *the same measured disturbance*.
Both measurements must have additive errors independent of each other, target
innovations and the latent sources. A false design claim cannot be detected
from an observational matrix. No intervention or identity is inferred.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class MultiviewRanking:
    ranked_edges: frozenset[tuple[int, int, int]]
    unresolved_targets: tuple[int, ...]
    scope: str = (
        "conditional on paired independent sensor error and exogenous lagged model"
    )
    certified: bool = False


def _normal(a, b, y):
    # For A = X + e1, B = X + e2, independent errors give E[A'B] = E[X'X].
    # Symmetrization is essential: the finite-sample cross Gram isn't exactly symmetric.
    gram = (a.T @ b + b.T @ a) / 2
    eigen = np.linalg.eigvalsh(gram)
    if len(eigen) == 0 or eigen[0] <= max(eigen[-1], 1.0) / 2_000:
        return None
    rhs = (a + b).T @ y / 2
    return gram, np.linalg.solve(gram, rhs)


def _estimate(a, b, y):
    # Estimate disturbance persistence with cross-view residual autocovariance,
    # so the paired independent measurement errors do not inflate variance.
    a, b, y = a.copy(), b.copy(), y.copy()
    a -= a.mean(axis=0)
    b -= b.mean(axis=0)
    y -= y.mean()
    rho = 0.0
    for _ in range(8):
        aa, bb, yy = a[1:] - rho * a[:-1], b[1:] - rho * b[:-1], y[1:] - rho * y[:-1]
        fit = _normal(aa, bb, yy)
        if fit is None:
            return None
        g, coef = fit
        e, f = y - a @ coef, y - b @ coef
        variance = e[:-1] @ f[:-1]
        if variance <= 1.0e-7 * max(y @ y, 1.0):
            return None
        new_rho = float(
            np.clip((e[1:] @ f[:-1] + f[1:] @ e[:-1]) / (2 * variance), -0.93, 0.93)
        )
        if abs(new_rho - rho) < 1e-3:
            break
        rho = (rho + new_rho) / 2
    aa, bb, yy = a[1:] - rho * a[:-1], b[1:] - rho * b[:-1], y[1:] - rho * y[:-1]
    fit = _normal(aa, bb, yy)
    if fit is None:
        return None
    g, coef = fit
    # Use equally weighted moment residuals; HAC accounts for correlated
    # structural fluctuations and the lag-window overlap. This is a ranking
    # statistic, not a calibrated interval after nuisance estimation.
    z = (aa * (yy - bb @ coef)[:, None] + bb * (yy - aa @ coef)[:, None]) / 2
    z -= z.mean(axis=0)
    cov = z.T @ z
    width = int(len(z) ** (1 / 3))
    for lag in range(1, width + 1):
        c = z[lag:].T @ z[:-lag]
        cov += (1 - lag / (width + 1)) * (c + c.T)
    inv = np.linalg.inv(g)
    se = np.sqrt(np.maximum(np.diag(inv @ cov @ inv.T), 0.0))
    if not np.isfinite(se).all() or np.min(se) < 1.0e-10:
        return None
    return coef, se


def rank(observed, view_a, view_b, order=6):
    """Return all substantial adjusted lag hypotheses and flagged non-rankable targets.

    This research function consumes caller-supplied local arrays only. It
    cannot certify the required unknown-error, timing, linearity, stability
    or confounder-coverage assumptions. Silent gaps are prohibited.
    """
    x, a, b = (np.asarray(value, dtype=float) for value in (observed, view_a, view_b))
    if a.ndim == 1:
        a = a[:, None]
    if b.ndim == 1:
        b = b[:, None]
    if (
        x.ndim != 2
        or a.ndim != 2
        or a.shape != b.shape
        or len(x) != len(a)
        or a.shape[1] < 1
        or x.shape[1] < 2
        or not 1 <= order <= 12
    ):
        raise ValueError("incompatible synchronized series or order")
    n, d = x.shape
    q = a.shape[1]
    unavailable = MultiviewRanking(frozenset(), tuple(range(d)))
    if (
        n < max(150, 12 * order * (d - 1 + q))
        or d + q > 16
        or not all(np.isfinite(value).all() for value in (x, a, b))
    ):
        return unavailable
    # An identical replicate (including scaled identical measurements) supplies
    # no empirical evidence for distinct sensor errors. Do not report adjusted
    # hypotheses from that degenerate design.
    xs = x.std(axis=0)
    zs = np.sqrt((a.var(axis=0) + b.var(axis=0)) / 2)
    if min(xs.min(), zs.min()) <= 1e-10:
        return unavailable
    x = (x - x.mean(axis=0)) / xs
    a = (a - a.mean(axis=0)) / zs
    b = (b - b.mean(axis=0)) / zs
    if np.any(
        np.abs(np.sum(a * b, axis=0))
        / np.sqrt((a * a).sum(axis=0) * (b * b).sum(axis=0))
        > 0.999999
    ):
        return unavailable
    t = np.arange(order, n)
    # Include all allowed node-lags and measured-disturbance lags, not merely
    # those exhibiting a strong marginal association.
    xa = np.column_stack([x[t - l] for l in range(1, order + 1)])
    za = np.column_stack([a[t - l] for l in range(1, order + 1)])
    zb = np.column_stack([b[t - l] for l in range(1, order + 1)])
    edges = set()
    unresolved = []
    for j in range(d):
        cols = np.flatnonzero(np.arange(d * order) % d != j)
        r = _estimate(
            np.column_stack([xa[:, cols], za]),
            np.column_stack([xa[:, cols], zb]),
            x[t, j],
        )
        if r is None:
            unresolved.append(j)
            continue
        coef, se = r
        for idx in cols[np.abs(coef[: len(cols)]) >= 4 * se[: len(cols)]]:
            edges.add((int(idx % d), j, int(idx // d + 1)))
    return MultiviewRanking(frozenset(edges), tuple(unresolved))


def infer(observed, view_a, view_b, order=6):
    """Point-ranked graph only. Retain unresolved targets via rank() for review."""
    return set(rank(observed, view_a, view_b, order).ranked_edges)
