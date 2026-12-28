"""Bounded offline normal-history comparators. No labels, routing, or effects."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np
from scipy.signal import lfilter


def _values(x: np.ndarray, *, fit=False) -> np.ndarray:
    if not isinstance(x, np.ndarray) or x.ndim != 2 or x.dtype.kind not in "fiu":
        raise ValueError("expected numeric channel matrix")
    n, d = x.shape
    if not (2 <= d <= 128 and (d + 1 if fit else 1) <= n <= 50_000 and n*d <= 4_000_000):
        raise ValueError("matrix exceeds fitted sample/channel limits")
    if not np.isfinite(x).all() or np.any(x > 1e100) or np.any(x < -1e100):
        raise ValueError("invalid finite telemetry")
    return x.astype(float, copy=False)


def _iqr(x: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(x, (25, 75), axis=0)
    return (hi - lo) / 1.349


def _top(x: np.ndarray) -> np.ndarray:
    k = ceil(sqrt(x.shape[1]))
    return np.partition(np.abs(x), -k, axis=1)[:, -k:].mean(axis=1)


@dataclass(frozen=True)
class NormalSubspace:
    median: np.ndarray
    scale: np.ndarray
    center: np.ndarray
    basis: np.ndarray
    residual_scale: np.ndarray

    @classmethod
    def fit(cls, normal_history: np.ndarray) -> NormalSubspace:
        x = _values(normal_history, fit=True)
        median = np.median(x, axis=0)
        scale = np.maximum(np.maximum(_iqr(x), .02 * np.ptp(x, axis=0)), 1e-9)
        z = np.clip((x - median) / scale, -8, 8)
        center = z.mean(axis=0)
        z -= center
        eigen, axes = np.linalg.eigh(z.T @ z / len(z))
        eigen = np.maximum(0, eigen[::-1])
        axes = axes[:, ::-1]
        if eigen[0] > 0:
            cumulative = eigen.cumsum()
            edge = eigen[np.searchsorted(cumulative, .90 * cumulative[-1])]
            # Keep the whole numerical eigenspace; channel order must not cut a tie.
            axes = axes[:, eigen >= edge - np.finfo(float).eps * len(eigen) * eigen[0]]
        else:
            axes = axes[:, :0]
        residual = z - (z @ axes) @ axes.T
        residual_scale = np.maximum(.25, _iqr(residual))
        fields = (median, scale, center, axes.copy(), residual_scale)
        for v in fields:
            v.setflags(write=False)
        return cls(*fields)

    def scores(self, values: np.ndarray) -> np.ndarray:
        """Paired marginal/subspace scores; reset each independent observation stream."""
        x = _values(values)
        if x.shape[1] != self.median.size:
            raise ValueError("channel width differs from fitting history")
        z = np.clip((x - self.median) / self.scale, -8, 8)
        base = _top(z)
        z -= self.center
        residual = np.clip((z - (z @ self.basis) @ self.basis.T) / self.residual_scale, -8, 8)
        slow = lfilter([.1], [1, -.9], residual, axis=0)
        combined = np.maximum(_top(residual), 2 * _top(slow))
        return lfilter([.2], [1, -.8], np.column_stack((base, combined)), axis=0)

    def huber_drift_scores(
        self,
        values: np.ndarray,
        *,
        drift_alpha: float = 0.0005,
        huber_clip: float = 1.5,
        smooth_alpha: float = 0.20,
        fast_alpha: float = 0.55,
        fast_weight: float = 0.85,
        top2_weight: float = 0.35,
    ) -> np.ndarray:
        """Strictly causal Huberized dual-rate drift-adaptive multivariate anomaly score.

        Adapts slowly to normal workload drift while Huber-clamping large departures
        so sustained anomalies cannot poison the running baseline. Combines a slow
        EWMA head (low FPR, sustained shifts) with a fast EWMA head (sharp short bursts)
        and blends top-k and top-2 channel magnitudes to catch localized faults.
        """
        x = _values(values)
        if x.shape[1] != self.median.size:
            raise ValueError("channel width differs from fitting history")
        z_raw = (x - self.median) / self.scale
        n, d = z_raw.shape
        z_out = np.empty((n, d), dtype=float)
        mu = np.zeros(d, dtype=float)
        for t in range(n):
            diff = z_raw[t] - mu
            z_out[t] = np.clip(diff, -8.0, 8.0)
            mu += drift_alpha * np.clip(diff, -huber_clip, huber_clip)
        abs_z = np.abs(z_out)
        raw = _top(abs_z)
        if top2_weight > 0.0 and d >= 2:
            top2 = np.partition(abs_z, -2, axis=1)[:, -2:].mean(axis=1)
            raw = (1.0 - top2_weight) * raw + top2_weight * top2
        slow = lfilter([smooth_alpha], [1.0, -(1.0 - smooth_alpha)], raw)
        if fast_weight > 0.0:
            fast = lfilter([fast_alpha], [1.0, -(1.0 - fast_alpha)], raw)
            return np.maximum(slow, fast_weight * fast)
        return slow
