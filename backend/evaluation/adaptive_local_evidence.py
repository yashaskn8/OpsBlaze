"""Normal-reference adaptive multivariate evidence and causal incident accumulation.

Research-only, no labels or effects. Adapt location and dispersion slowly in
marginal and conditional projection spaces while bounding each update. A
persistent fault may still contaminate adaptation; this is not a calibrated
failure probability, nor a guarantee of identifying true incidents.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.evaluation.regime_conditional import _energy, _fit_conditional, _matrix, _scale

_LOCATION_ALPHA = 1. / 512
_DISPERSION_ALPHA = 1. / 256


def _adaptive_evidence(features: np.ndarray) -> np.ndarray:
    """Score against t-1's local reference, then apply bounded influence."""
    d = features.shape[1]
    location = np.zeros(d)
    dispersion = np.ones(d)
    out = np.empty_like(features, dtype=float)
    for t, row in enumerate(features):
        residual = row - location
        # Neither an extreme point nor a persistent shift is allowed to
        # reconstruct the reference using the same observation being scored.
        out[t] = np.log1p(np.abs(residual) / dispersion)
        location += _LOCATION_ALPHA * np.clip(residual, -2. * dispersion, 2. * dispersion)
        proposed = np.abs(residual) * np.sqrt(np.pi / 2.) - dispersion
        dispersion += _DISPERSION_ALPHA * np.clip(proposed, -.5 * dispersion, .5 * dispersion)
        np.clip(dispersion, .25, 8., out=dispersion)
    return out


def _accumulate(surprise: np.ndarray) -> np.ndarray:
    """Decayed nonnegative excess evidence with an isolated-burst witness."""
    evidence = 0.
    values = np.empty(len(surprise))
    excess = np.clip(surprise - 1., -1., 3.)
    burst = .5 * np.clip(surprise, 0., 8.)
    for t, step in enumerate(excess):
        evidence = max(0., .9 * evidence + float(step))
        values[t] = max(evidence, burst[t])
    return values


@dataclass(frozen=True, slots=True)
class AdaptiveLocalEvidence:
    median: np.ndarray
    scale: np.ndarray
    conditional_center: np.ndarray
    conditional_transform: np.ndarray
    feature_center: np.ndarray
    feature_scale: np.ndarray
    raw_center: float
    raw_scale: float

    @classmethod
    def fit(cls, history: np.ndarray) -> AdaptiveLocalEvidence:
        x = _matrix(history, fitting=True)
        median, scale = np.median(x, axis=0), _scale(x)
        z = np.arcsinh((x - median) / scale)
        center, transform = _fit_conditional(z)
        components = np.column_stack((z, (z - center) @ transform))
        feature_center = np.median(components, axis=0)
        feature_scale = np.maximum(_scale(components), .05)
        fields = (median, scale, center, transform, feature_center, feature_scale)
        for array in fields:
            array.setflags(write=False)
        provisional = cls(*fields, 0., 1.)
        reference = provisional.raw_score(history)
        q25, q50, q75 = np.quantile(reference, [.25, .50, .75])
        return cls(*fields, float(q50), max(float((q75 - q25) / 1.349), .05))

    def raw_score(self, values: np.ndarray) -> np.ndarray:
        x = _matrix(values)
        if x.shape[1] != self.median.size:
            raise ValueError("channel width differs from reference")
        z = np.arcsinh((x - self.median) / self.scale)
        components = np.column_stack((z, (z - self.conditional_center) @ self.conditional_transform))
        local = (components - self.feature_center) / self.feature_scale
        scores = _adaptive_evidence(local)
        d = self.median.size
        return np.maximum(_energy(scores[:, :d]), _energy(scores[:, d:]))

    def scores(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        raw = self.raw_score(values)
        surprise = (raw - self.raw_center) / self.raw_scale
        return raw, _accumulate(surprise)
