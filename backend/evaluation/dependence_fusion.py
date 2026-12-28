"""Grouped out-of-fold combination of bounded producer departure scores.

Calibration is an independent downstream decision, not part of model fitting.
Neither a score nor its absence establishes operational/security truth.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

FAMILIES = ("logs", "metrics", "traces")


@dataclass(frozen=True, slots=True)
class FusionModel:
    features: tuple[str, ...]
    fill: tuple[float, ...]
    logistic: tuple[float, ...]  # intercept, then producer coefficients
    weights: tuple[float, ...]  # continuous OOF error correlation penalty
    oof_pairs: int

    def predict(self, row: Mapping[str, float]) -> dict[str, float | None]:
        keys = [i for i, k in enumerate(self.features) if k in row]
        if not keys:
            return dict.fromkeys(("regularized", "dependence", "simple_mean", "simple_max", "strict_majority"))
        observed = [float(row[self.features[i]]) for i in keys]
        if any(not np.isfinite(x) or not 0 <= x <= 1 for x in observed):
            raise ValueError("invalid bounded departure")
        # Filling with DEV medians denotes "no contribution beyond typical
        # evidence", not missingness as a predictive feature.
        vec = np.array([1.0, *(row.get(k, center) for k, center in zip(self.features, self.fill, strict=True))])
        z = float(np.dot(vec, self.logistic))
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -40, 40)))
        w = [self.weights[i] for i in keys]
        dep = float(np.dot(w, observed) / sum(w)) if sum(w) > 0 else None
        return {
            "regularized": float(p), "dependence": dep,
            "simple_mean": sum(observed)/len(observed), "simple_max": max(observed),
            "strict_majority": sorted(observed,reverse=True)[len(observed)//2],
        }


def _ridge_logit(x: np.ndarray, y: np.ndarray) -> tuple[float, ...]:
    """Deterministic damped Newton iterations, fixed regularization, no tuning."""
    beta = np.zeros(x.shape[1])
    reg = np.diag([1e-6, *([1.0] * (x.shape[1] - 1))])
    for _ in range(24):
        pred = 1 / (1+np.exp(-np.clip(x @ beta, -40, 40)))
        grad = x.T @ (pred-y) + reg @ beta
        hess = (x.T * (pred*(1-pred))) @ x + reg
        step = np.linalg.solve(hess, grad)
        beta -= np.clip(step, -2, 2)
        if np.linalg.norm(step) < 1e-9:
            break
    return tuple(beta.tolist())


def fit_oof(pairs: Sequence[tuple[str, Mapping[str, float], Mapping[str, float]]]) -> FusionModel:
    """Each normal/injected pair contains predictions from references excluding its entire case.

    Caller owns reference folds. Group IDs must be distinct. The meta learner
    never invokes an extractor or accesses final evaluation observations.
    """
    if len(pairs) < 4 or len({p[0] for p in pairs}) != len(pairs):
        raise ValueError("insufficient or repeated OOF case groups")
    rows = [row for _, normal, incident in pairs for row in (normal, incident)]
    features = tuple(f for f in FAMILIES if sum(f in r for r in rows) >= 6)
    if not features:
        raise ValueError("insufficient producer support")
    med = [float(np.median([row[f] for row in rows if f in row])) for f in features]
    design = np.array([[r.get(f,m) for f,m in zip(features,med,strict=True)] for r in rows])
    if not np.all(np.isfinite(design) & (design>=0) & (design<=1)):
        raise ValueError("invalid OOF scores")
    y = np.tile([0,1],len(pairs))
    logit = _ridge_logit(np.column_stack((np.ones(len(rows)), design)), y)
    # Estimate dependence of ranking mistakes on matched complete pairs. Each
    # producer has one chance to rank the incident higher, and repeated role
    # views of a producer cannot increase its weight. Positive error dependence
    # subtracts effective independent support. Shrink correlations for small n.
    error = np.full((len(pairs), len(features)), np.nan)
    for i, (_, normal, incident) in enumerate(pairs):
        for j, f in enumerate(features):
            if f in normal and f in incident:
                error[i,j] = 1.0 if normal[f] > incident[f] else .5 if normal[f] == incident[f] else 0.0
    weights = []
    for j in range(len(features)):
        mask = np.isfinite(error[:,j])
        reliability = (1 + np.sum(1-error[mask,j])) / (2 + mask.sum())
        penalty = 1.0
        for k in range(len(features)):
            if k == j:
                continue
            overlap = mask & np.isfinite(error[:,k])
            n = int(overlap.sum())
            if n >= 4 and np.std(error[overlap,j]) > 0 and np.std(error[overlap,k]) > 0:
                rho = float(np.corrcoef(error[overlap,j],error[overlap,k])[0,1])
                penalty += max(0.0,rho)*n/(n+8)
        weights.append(float(reliability/penalty))
    return FusionModel(features, tuple(med), logit, tuple(weights), len(pairs))
