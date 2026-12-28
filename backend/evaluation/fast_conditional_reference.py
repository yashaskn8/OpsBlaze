"""Compiled, bounded causal multivariate reference and short-memory alert evidence.

Research only. A fixed robust marginal/conditional projection is fitted using
prior reference observations. Winsorized local moments update only *after* a
row is scored; using compiled filters avoids the previous Python per-row
vector adaptation. Fixed projection and bounded adaptation do not establish
a guarantee against sustained fault contamination or distribution shift.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.regime_conditional import _energy, _fit_conditional, _matrix, _scale

_CHUNK = 2048
_MEAN_ALPHA = 1. / 256
_SCALE_ALPHA = 1. / 128


def _prior_filter(values: np.ndarray, state: np.ndarray, alpha: float) -> tuple[np.ndarray, np.ndarray]:
    """Exact t-1 causal EW reference, including continuity between chunks."""
    post, _ = lfilter([alpha], [1., alpha - 1.], values, axis=0,
                      zi=((1. - alpha) * state)[None, :])
    previous = np.empty_like(post)
    previous[0] = state
    previous[1:] = post[:-1]
    return previous, post[-1].copy()


def _adapt_chunk(features: np.ndarray, location: np.ndarray, dispersion: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    # An extreme observation contributes its true nonconformity, but only
    # the winsorized value affects subsequent references. Dispersion updates
    # use the previous center, not the center after observing the same point.
    clipped = np.clip(features, -4., 4.)
    previous, next_location = _prior_filter(clipped, location, _MEAN_ALPHA)
    target = np.clip(np.abs(clipped - previous) * np.sqrt(np.pi / 2.), 0., 4.)
    scale, next_dispersion = _prior_filter(target, dispersion, _SCALE_ALPHA)
    score = np.log1p(np.abs(features - previous) / np.clip(scale, .5, 4.))
    return score, next_location, next_dispersion


def _fast_evidence(raw: np.ndarray) -> np.ndarray:
    # Direct witness contributes immediately; compiled short/long evidence
    # heads retain nearby support without long CUSUM build-up.
    fast = lfilter([.55], [1., -.45], raw)
    slow = lfilter([.20], [1., -.80], raw)
    return np.maximum.reduce((.85 * raw, fast, .85 * slow))


def immediate_hysteresis(score: np.ndarray, high: float, low: float) -> np.ndarray:
    """No cooldown or minimum hold. Enter above high, release at/below low."""
    s = np.asarray(score, dtype=float)
    if s.ndim != 1 or not np.isfinite(s).all() or not np.isfinite([high, low]).all() or low > high:
        raise ValueError("invalid finite score/threshold vector")
    # State changes exactly at threshold witnesses. Carry the most recent
    # witness with vectorized index propagation rather than a per-point loop.
    # When high == low, strict entry remains unchanged; ties release.
    entered, released = s > high, s <= low
    index = np.arange(len(s), dtype=np.int64)
    latest = np.maximum.accumulate(np.where(entered | released, index, -1))
    return (latest >= 0) & entered[np.maximum(latest, 0)]


@dataclass(frozen=True, slots=True)
class FastConditionalReference:
    median: np.ndarray
    scale: np.ndarray
    conditional_center: np.ndarray
    conditional_transform: np.ndarray
    feature_center: np.ndarray
    feature_scale: np.ndarray

    @classmethod
    def fit(cls, history: np.ndarray) -> FastConditionalReference:
        x = _matrix(history, fitting=True)
        median = np.median(x, axis=0)
        scale = _scale(x)
        z = np.arcsinh((x - median) / scale)
        center, transform = _fit_conditional(z)
        features = np.column_stack((z, (z - center) @ transform))
        feature_center = np.median(features, axis=0)
        feature_scale = np.maximum(_scale(features), .05)
        arrays = (median, scale, center, transform, feature_center, feature_scale)
        for a in arrays:
            a.setflags(write=False)
        return cls(*arrays)

    def score(self, values: np.ndarray, *, adaptive: bool) -> np.ndarray:
        x = _matrix(values)
        d = self.median.size
        if x.shape[1] != d:
            raise ValueError("channel width differs from reference")
        raw = np.empty(len(x))
        location, dispersion = np.zeros(2 * d), np.ones(2 * d)
        for start in range(0, len(x), _CHUNK):
            end = min(start + _CHUNK, len(x))
            z = np.arcsinh((x[start:end] - self.median) / self.scale)
            f = (np.column_stack((z, (z - self.conditional_center) @ self.conditional_transform))
                 - self.feature_center) / self.feature_scale
            if adaptive:
                q, location, dispersion = _adapt_chunk(f, location, dispersion)
            else:
                q = np.log1p(np.abs(f))
            raw[start:end] = np.maximum(_energy(q[:, :d]), _energy(q[:, d:]))
        return _fast_evidence(raw)
