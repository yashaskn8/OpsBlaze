"""Bounded offline normal-history comparators. No labels, routing, or effects."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, isfinite, sqrt
from numbers import Real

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


def _finite_real(value: object) -> bool:
    if not isinstance(value, Real) or isinstance(value, bool):
        return False
    try:
        return isfinite(value)
    except (OverflowError, ValueError, TypeError):
        return False


def _iqr(x: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(x, (25, 75), axis=0)
    return (hi - lo) / 1.349


def _top(x: np.ndarray) -> np.ndarray:
    k = ceil(sqrt(x.shape[1]))
    return np.partition(np.abs(x), -k, axis=1)[:, -k:].mean(axis=1)


def _huber_z(
    x: np.ndarray,
    median: np.ndarray,
    scale: np.ndarray,
    *,
    drift_alpha: float,
    huber_clip: float,
) -> np.ndarray:
    """Strictly causal Huber-clamped drift-adaptive standardization."""
    z_raw = (x - median) / scale
    n, d = z_raw.shape
    z_out = np.empty((n, d), dtype=float)
    mu = np.zeros(d, dtype=float)
    for t in range(n):
        diff = z_raw[t] - mu
        z_out[t] = np.clip(diff, -8.0, 8.0)
        mu += drift_alpha * np.clip(diff, -huber_clip, huber_clip)
    return z_out


def _dual_ewma(
    raw: np.ndarray,
    *,
    slow_alpha: float = 0.20,
    fast_alpha: float = 0.55,
    fast_weight: float = 0.85,
) -> np.ndarray:
    slow = lfilter([slow_alpha], [1.0, -(1.0 - slow_alpha)], raw)
    if fast_weight > 0.0:
        fast = lfilter([fast_alpha], [1.0, -(1.0 - fast_alpha)], raw)
        return np.maximum(slow, fast_weight * fast)
    return slow


def _robust_center_scale(scores: np.ndarray) -> tuple[float, float]:
    med = float(np.median(scores))
    q25, q75 = np.percentile(scores, (25, 75))
    return med, max(float(q75 - q25) / 1.349, 0.25)


@dataclass(frozen=True)
class MultivariateQuadDetector:
    """Four-component strictly causal detector: Huber top-k/top-2, Huber L2, Ledoit-Wolf LOCO, and KMeans-4 regimes.

    Uses lazy optional scikit-learn imports inside `fit` so `normal_subspace` keeps minimal top-level deps.
    """

    subspace: NormalSubspace
    loco_mat: np.ndarray
    loco_iqr: np.ndarray
    centers: np.ndarray
    regime_iqr: np.ndarray
    cal_stats: tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    drift_alpha: float = 0.002
    huber_clip: float = 1.2
    weights: tuple[float, float, float, float] = (0.30, 0.30, 0.20, 0.20)

    @classmethod
    def fit(
        cls,
        fit_history: np.ndarray,
        *,
        cal_history: np.ndarray | None = None,
        n_regimes: int = 4,
        ridge: float = 0.05,
        drift_alpha: float = 0.002,
        huber_clip: float = 1.2,
        weights: tuple[float, float, float, float] = (0.30, 0.30, 0.20, 0.20),
    ) -> MultivariateQuadDetector:
        from sklearn.cluster import KMeans
        from sklearn.covariance import LedoitWolf

        if (not all(_finite_real(v) for v in (drift_alpha, huber_clip, ridge))
                or not 0.0 <= drift_alpha <= 0.1 or huber_clip <= 0.0 or ridge <= 0.0
                or type(n_regimes) is not int or not 1 <= n_regimes <= 32):
            raise ValueError("invalid MultivariateQuadDetector hyperparameters")
        if (len(weights) != 4 or any(not _finite_real(w) or w < 0.0 for w in weights)
                or not 0.0 < sum(float(w) for w in weights) <= 1e6):
            raise ValueError("weights must be four finite nonnegative values with total in (0, 1e6]")
        drift_alpha, huber_clip, ridge = float(drift_alpha), float(huber_clip), float(ridge)
        if not 0.0 <= drift_alpha <= 0.1 or huber_clip <= 0.0 or ridge <= 0.0:
            raise ValueError("invalid MultivariateQuadDetector hyperparameters in working precision")
        weights = tuple(float(w) for w in weights)
        sub = NormalSubspace.fit(fit_history)
        x_fit = _values(fit_history, fit=True)
        z_fit = np.clip((x_fit - sub.median) / sub.scale, -8.0, 8.0) - sub.center
        d = z_fit.shape[1]
        cov = LedoitWolf(assume_centered=True).fit(z_fit).covariance_
        prec = np.linalg.inv(cov + ridge * np.eye(d))
        loco_mat = prec / np.maximum(np.diag(prec), 1e-6)[None, :]
        loco_iqr = np.maximum(0.25, _iqr(z_fit @ loco_mat))
        k_eff = min(n_regimes, max(1, len(z_fit)))
        km = KMeans(n_clusters=k_eff, n_init=5, random_state=1729).fit(z_fit)
        centers = km.cluster_centers_.copy()
        regime_iqr = np.maximum(0.25, _iqr(z_fit - centers[km.labels_]))
        for arr in (loco_mat, loco_iqr, centers, regime_iqr):
            arr.setflags(write=False)

        placeholder = cls(
            subspace=sub, loco_mat=loco_mat, loco_iqr=loco_iqr, centers=centers,
            regime_iqr=regime_iqr,
            cal_stats=((0.0, 1.0), (0.0, 1.0), (0.0, 1.0), (0.0, 1.0)),
            drift_alpha=drift_alpha, huber_clip=huber_clip, weights=weights,
        )
        cal_x = x_fit if cal_history is None else _values(cal_history)
        if cal_x.shape[1] != d:
            raise ValueError("calibration width differs from fitting history")
        comps = placeholder.raw_components(cal_x)
        cal_stats = tuple(_robust_center_scale(comps[:, j]) for j in range(4))
        return cls(
            subspace=sub, loco_mat=loco_mat, loco_iqr=loco_iqr, centers=centers,
            regime_iqr=regime_iqr, cal_stats=cal_stats,  # type: ignore[arg-type]
            drift_alpha=drift_alpha, huber_clip=huber_clip, weights=weights,
        )

    def raw_components(self, values: np.ndarray) -> np.ndarray:
        x = _values(values)
        if x.shape[1] != self.subspace.median.size:
            raise ValueError("channel width differs from fitting history")
        zh = _huber_z(x, self.subspace.median, self.subspace.scale,
                      drift_alpha=self.drift_alpha, huber_clip=self.huber_clip)
        zc = zh - self.subspace.center
        abs_z = np.abs(zh)
        top_k = _top(abs_z)
        top2 = np.partition(abs_z, -2, axis=1)[:, -2:].mean(axis=1)
        dh = _dual_ewma(0.65 * top_k + 0.35 * top2)
        l2 = _dual_ewma(np.sqrt(np.mean(abs_z * abs_z, axis=1)))
        loco = _dual_ewma(_top(np.abs(np.clip((zc @ self.loco_mat) / self.loco_iqr, -8.0, 8.0))))
        # Chunk nearest-regime distance to keep peak allocation strictly bounded on long streams.
        km_raw = np.empty(len(zc), dtype=float)
        block = min(2048, max(1, 2_097_152 // (len(self.centers) * zc.shape[1])))
        for s in range(0, len(zc), block):
            seg = zc[s:s + block]
            dd = np.sum((seg[:, None, :] - self.centers[None, :, :]) ** 2, axis=2)
            nearest = self.centers[np.argmin(dd, axis=1)]
            km_raw[s:s + len(seg)] = _top(np.abs(np.clip((seg - nearest) / self.regime_iqr, -8.0, 8.0)))
        km4 = _dual_ewma(km_raw)
        return np.column_stack((dh, l2, loco, km4))

    def score(self, values: np.ndarray) -> np.ndarray:
        """Return calibrated weighted multivariate anomaly score (strictly causal)."""
        comps = self.raw_components(values)
        total = np.zeros(len(comps), dtype=float)
        for j, w in enumerate(self.weights):
            if w > 0.0:
                med, iqr = self.cal_stats[j]
                total += w * ((comps[:, j] - med) / iqr)
        return total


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
        if (not all(_finite_real(v) for v in (
                drift_alpha, huber_clip, smooth_alpha, fast_alpha, fast_weight, top2_weight))
                or not 0.0 <= drift_alpha <= 1.0 or huber_clip <= 0.0
                or not 0.0 < smooth_alpha <= 1.0 or not 0.0 < fast_alpha <= 1.0
                or not 0.0 <= fast_weight <= 1.0 or not 0.0 <= top2_weight <= 1.0):
            raise ValueError("invalid Huber drift scoring hyperparameters")
        drift_alpha, huber_clip, smooth_alpha, fast_alpha, fast_weight, top2_weight = (
            float(v) for v in (drift_alpha, huber_clip, smooth_alpha, fast_alpha, fast_weight, top2_weight)
        )
        if (not 0.0 <= drift_alpha <= 1.0 or huber_clip <= 0.0
                or not 0.0 < smooth_alpha <= 1.0 or not 0.0 < fast_alpha <= 1.0
                or not 0.0 <= fast_weight <= 1.0 or not 0.0 <= top2_weight <= 1.0):
            raise ValueError("invalid Huber drift scoring hyperparameters in working precision")
        x = _values(values)
        if x.shape[1] != self.median.size:
            raise ValueError("channel width differs from fitting history")
        z_out = _huber_z(x, self.median, self.scale, drift_alpha=drift_alpha, huber_clip=huber_clip)
        abs_z = np.abs(z_out)
        raw = _top(abs_z)
        if top2_weight > 0.0 and x.shape[1] >= 2:
            top2 = np.partition(abs_z, -2, axis=1)[:, -2:].mean(axis=1)
            raw = (1.0 - top2_weight) * raw + top2_weight * top2
        return _dual_ewma(raw, slow_alpha=smooth_alpha, fast_alpha=fast_alpha, fast_weight=fast_weight)
