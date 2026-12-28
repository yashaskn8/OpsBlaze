"""Causal normal-history multivariate comparator with regime-dependent residuals.

Prior telemetry determines the forecast regime. Current values do not switch
the forecast's conditioning retrospectively. Regime membership and covariance
are fitted on normal reference history only. This is observational anomaly
evidence, never a probability of failure or authorization for response.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np
from scipy.signal import lfilter

_MAX_ROWS = 50_000
_MAX_CHANNELS = 128
_MAX_CELLS = 4_000_000


def _matrix(raw: np.ndarray, *, fitting: bool = False) -> np.ndarray:
    if not isinstance(raw, np.ndarray) or raw.ndim != 2 or raw.dtype.kind not in "fiu":
        raise ValueError("expected numeric observations-by-channels matrix")
    n, d = raw.shape
    if not (2 <= d <= _MAX_CHANNELS
            and (max(128, 8 * d) if fitting else 1) <= n <= _MAX_ROWS
            and n * d <= _MAX_CELLS):
        raise ValueError("unsupported matrix shape or fitting budget")
    if not np.isfinite(raw).all() or np.any(np.abs(raw.astype(float, copy=False)) > 1e100):
        raise ValueError("telemetry outside finite range")
    return raw.astype(float, copy=False)


def _scale(x: np.ndarray) -> np.ndarray:
    # A bounded robust scale, tolerant of quiet/constant dimensions.
    q05, q25, q75, q95 = np.quantile(x, [0.05, 0.25, 0.75, 0.95], axis=0)
    return np.maximum.reduce(((q75 - q25) / 1.349, 0.05 * (q95 - q05), np.full(x.shape[1], 1e-9)))


def _fit_conditional(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Shrink covariance and return normalized leave-one-channel-out residual map."""
    center = np.median(x, axis=0)
    dx = x - center
    # Clipping only while estimating covariance prevents rare training
    # excursions from arbitrarily loosening ordinary residual constraints.
    s = np.maximum(_scale(x), .05)
    u = np.clip(dx / s, -5., 5.)
    cov = u.T @ u / len(u)
    shrink = .15 * np.diag(np.maximum(np.diag(cov), .1)) + .05 * np.eye(len(s))
    prec = np.linalg.solve(.85 * cov + shrink, np.eye(len(s)))
    transform = (prec / np.sqrt(np.maximum(np.diag(prec), 1e-12))[None, :]) / s[:, None]
    return center, transform


def _energy(v: np.ndarray) -> np.ndarray:
    # Top-k average recognizes a change in a subset of channels but does not
    # let a single dimension with large engineering units dominate.
    k = ceil(sqrt(v.shape[1]))
    u = np.abs(v)
    return 0.5 * (np.partition(u, -k, axis=1)[:, -k:].mean(axis=1) + u.max(axis=1))


def _immutable(*arrays: np.ndarray) -> None:
    for a in arrays:
        a.setflags(write=False)


@dataclass(frozen=True, slots=True)
class RegimeConditionalInnovation:
    median: np.ndarray
    scale: np.ndarray
    direction: np.ndarray
    cuts: np.ndarray
    coefficient: np.ndarray
    offset: np.ndarray
    level_center: np.ndarray
    level_transform: np.ndarray
    innovation_center: np.ndarray
    innovation_transform: np.ndarray
    normalizers: np.ndarray

    @classmethod
    def fit(cls, normal: np.ndarray) -> RegimeConditionalInnovation:
        raw = _matrix(normal, fitting=True)
        median = np.median(raw, axis=0)
        scale = _scale(raw)
        x = np.clip((raw - median) / scale, -20.0, 20.0)
        past, current = x[:-1], x[1:]
        d = x.shape[1]
        _, axes = np.linalg.eigh(past.T @ past / len(past))
        direction = axes[:, -1].copy()
        projection = past @ direction
        cuts = np.unique(np.quantile(projection, [.25, .5, .75]))
        # Degenerate quantiles must not create unsupported regimes. Deterministic
        # adjacent merging avoids label-aware selection and sparse covariance fits.
        while len(cuts):
            row_regime = np.searchsorted(cuts, projection, side="right")
            sizes = np.bincount(row_regime, minlength=len(cuts) + 1)
            small = int(np.argmin(sizes))
            if sizes[small] >= max(32, 4 * d):
                break
            cuts = np.delete(cuts, min(small, len(cuts) - 1))
        row_regime = np.searchsorted(cuts, projection, side="right")

        # Global regularized AR(1) reduces parameter cost relative to a full
        # regression in each regime. Two deterministic robust refits downweight
        # unusual lag pairs; all inputs belong to the publisher normal history.
        weights = np.ones(len(past))
        for step in range(3):
            w = weights / weights.sum()
            xp, yp = w @ past, w @ current
            a, b = past - xp, current - yp
            coefficient = np.linalg.solve(a.T @ (w[:, None] * a) + .1 * np.eye(d), a.T @ (w[:, None] * b))
            offset = yp - xp @ coefficient
            innovation = current - (past @ coefficient + offset)
            if step < 2:
                err = np.abs(innovation - np.median(innovation, axis=0)) / np.maximum(_scale(innovation), .05)
                burden = np.sqrt(np.mean(err * err, axis=1))
                weights = np.minimum(1., 2. / np.maximum(burden, 2.))

        levels = [_fit_conditional(current[row_regime == region]) for region in range(len(cuts) + 1)]
        residuals = [_fit_conditional(innovation[row_regime == region]) for region in range(len(cuts) + 1)]
        level_center, level_transform = (np.stack(part) for part in zip(*levels, strict=True))
        innovation_center, innovation_transform = (np.stack(part) for part in zip(*residuals, strict=True))
        fields = (median, scale, direction, cuts, coefficient, offset,
                  level_center, level_transform, innovation_center, innovation_transform)
        _immutable(*fields)
        provisional = cls(*fields, np.ones(2))
        raw_scores = provisional.components(normal)[1:]
        # Work only with in-fit scores for combining channels. Operating
        # thresholds must be learned on a separate, chronological calibration.
        normalizers = np.maximum(np.quantile(raw_scores, .95, axis=0), .1)
        _immutable(normalizers)
        return cls(*fields, normalizers)

    def components(self, raw: np.ndarray) -> np.ndarray:
        x = _matrix(raw)
        if x.shape[1] != len(self.median):
            raise ValueError("channel width differs from fitted normal history")
        z = np.clip((x - self.median) / self.scale, -20., 20.)
        # An independent stream has no predecessor at index 0. Use the normal
        # origin only then; later rows depend exclusively on t and t-1.
        previous = np.vstack((np.zeros((1, z.shape[1])), z[:-1]))
        region = np.searchsorted(self.cuts, previous @ self.direction, side="right")
        innovation = z - (previous @ self.coefficient + self.offset)
        levels = np.full(len(z), np.inf)
        innovations = np.empty(len(z))
        for pos, (center, transform) in enumerate(zip(self.level_center, self.level_transform, strict=True)):
            # Compare present level to the closest known regime. This retains
            # persistent relationship departures even after the AR innovation
            # fades, while allowing transitions among known normal regimes.
            levels = np.minimum(levels, _energy((z - center) @ transform))
            mask = region == pos
            innovations[mask] = _energy((innovation[mask] - self.innovation_center[pos]) @ self.innovation_transform[pos])
        return np.column_stack((levels, innovations))

    def score(self, raw: np.ndarray) -> np.ndarray:
        comp = np.minimum(self.components(raw) / self.normalizers, 100.)
        evidence = comp.max(axis=1)
        # Identical nominal dual-rate smoothing as the current drift-adaptive
        # baseline so a distinct point anomaly is not excessively delayed.
        slow = lfilter([.20], [1., -.80], evidence)
        fast = lfilter([.55], [1., -.45], evidence)
        return np.maximum(slow, .85 * fast)
