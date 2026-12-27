"""Bounded prior-only temporal residual ranks for offline machine transfer.

A score is observational nonconformity, not a failure probability. All fits and
normal reference tables are immutable; no test-time training or label inputs.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np
from scipy.signal import lfilter

_MAX_ROWS = 50_000
_MAX_CHANNELS = 128
_MAX_CELLS = 4_000_000
_REFERENCE_MAX = 2048
_RIDGE = 0.05


def _matrix(values: np.ndarray, *, fitting: bool = False) -> np.ndarray:
    if (
        not isinstance(values, np.ndarray)
        or values.ndim != 2
        or values.dtype.kind not in "fiu"
    ):
        raise ValueError("expected an observations-by-channels numeric array")
    n, p = values.shape
    if (
        not 2 <= p <= _MAX_CHANNELS
        or not (max(128, 4 * p) if fitting else 1) <= n <= _MAX_ROWS
        or n * p > _MAX_CELLS
        or (fitting and 3 * n * p > _MAX_CELLS)
    ):
        raise ValueError("unsupported observation, channel or predictor design budget")
    if (
        not np.isfinite(values).all()
        or np.any(values > 1e100)
        or np.any(values < -1e100)
    ):
        raise ValueError("require bounded finite telemetry")
    return values.astype(float, copy=False)


def _design(x: np.ndarray) -> np.ndarray:
    # Every predictor at t stops strictly before x[t]. Zero is the fitted
    # median origin; reset at an independent segment, never pad with future.
    lag = np.zeros((len(x), 3 * x.shape[1]))
    for j, alpha in enumerate((1.0, 0.125, 0.03125)):
        p = x.shape[1]
        lag[1:, j * p : (j + 1) * p] = lfilter([alpha], [1.0, alpha - 1.0], x, axis=0)[
            :-1
        ]
    return lag


def _weighted_fit(
    design: np.ndarray, current: np.ndarray, w: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    total = float(w.sum())
    center = w @ design / total
    target = w @ current / total
    a, b = design - center, current - target
    lhs = a.T @ (a * (w / total)[:, None]) + _RIDGE * np.eye(a.shape[1])
    rhs = a.T @ (b * (w / total)[:, None])
    beta = np.linalg.solve(lhs, rhs)
    return beta, target - center @ beta


def _robust_forecast(z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    past, y = _design(z)[1:], z[1:]
    w = np.ones(len(y))
    for step in range(4):
        beta, offset = _weighted_fit(past, y, w)
        r = y - (past @ beta + offset)
        center = np.median(r, axis=0)
        if step < 3:
            scale = np.maximum(0.05, 1.4826 * np.median(np.abs(r - center), axis=0))
            rms = np.sqrt(np.mean(((r - center) / scale) ** 2, axis=1))
            w = 1.5 / np.maximum(1.5, rms)
    return beta, offset, center


def _reference(magnitude: np.ndarray) -> np.ndarray:
    n = len(magnitude)
    indices = np.linspace(0, n - 1, min(n, _REFERENCE_MAX), dtype=int)
    return np.sort(magnitude[indices], axis=0)


def _rank_evidence(magnitude: np.ndarray, reference: np.ndarray) -> np.ndarray:
    n = len(reference)
    scores = np.empty_like(magnitude)
    for j in range(magnitude.shape[1]):
        # Inclusive tail: exact repeated observations do not become extreme
        # merely because the reference has ties or flat channels.
        above_or_equal = n - np.searchsorted(
            reference[:, j], magnitude[:, j], side="left"
        )
        scores[:, j] = np.log((n + 1) / (above_or_equal + 1))
    return scores


def _aggregate(ranks: np.ndarray) -> np.ndarray:
    k = ceil(sqrt(ranks.shape[1]))
    top = np.partition(ranks, -k, axis=1)[:, -k:]
    return 0.5 * (top.mean(axis=1) + top.max(axis=1))


@dataclass(frozen=True, slots=True)
class TemporalResidualTail:
    median: np.ndarray
    scale: np.ndarray
    beta: np.ndarray
    offset: np.ndarray
    residual_center: np.ndarray
    level_reference: np.ndarray
    innovation_reference: np.ndarray

    @classmethod
    def fit(cls, normal_training: np.ndarray) -> TemporalResidualTail:
        """Split only the publisher-designated normal fitting history."""
        x = _matrix(normal_training, fitting=True)
        cut = 3 * len(x) // 4
        fit, ref = x[:cut], x[cut:]
        median = np.median(fit, axis=0)
        q25, q75 = np.percentile(fit, [25, 75], axis=0)
        scale = np.maximum.reduce(
            (
                (q75 - q25) / 1.349,
                0.02 * np.ptp(fit, axis=0),
                np.full(fit.shape[1], 1e-9),
            )
        )
        z = np.clip(np.arcsinh((fit - median) / scale), -20.0, 20.0)
        beta, offset, center = _robust_forecast(z)
        v = np.clip(np.arcsinh((ref - median) / scale), -20.0, 20.0)
        residual = v[1:] - (_design(v)[1:] @ beta + offset) - center
        fields = (
            median,
            scale,
            beta,
            offset,
            center,
            _reference(np.abs(v)),
            _reference(np.abs(residual)),
        )
        for array in fields:
            array.setflags(write=False)
        return cls(*fields)

    @property
    def state_bytes(self) -> int:
        return sum(
            a.nbytes
            for a in (
                self.median,
                self.scale,
                self.beta,
                self.offset,
                self.residual_center,
                self.level_reference,
                self.innovation_reference,
            )
        )

    def scores(self, values: np.ndarray) -> np.ndarray:
        """Whole independent segment, no change to any fitted arrays."""
        x = _matrix(values)
        p = self.median.size
        if x.shape[1] != p:
            raise ValueError("channel roster differs from fitting history")
        z = np.clip(np.arcsinh((x - self.median) / self.scale), -20.0, 20.0)
        level = _aggregate(_rank_evidence(np.abs(z), self.level_reference))
        innovation = np.zeros(len(x))
        # O(n*p) inputs/design bounded above. Avoid an extra >100MB
        # predictor matrix at maximum inference population by using blocks.
        past = np.zeros(3 * p)
        state = np.zeros((2, p))
        for a in range(0, len(z), 2048):
            b = min(a + 2048, len(z))
            chunk = z[a:b]
            design = np.empty((len(chunk), 3 * p))
            design[0] = past
            if len(chunk) > 1:
                design[1:, :p] = chunk[:-1]
            for j, alpha in enumerate((0.125, 0.03125)):
                smoothed, endpoint = lfilter(
                    [alpha],
                    [1.0, alpha - 1.0],
                    chunk,
                    axis=0,
                    zi=(1 - alpha) * state[j : j + 1],
                )
                design[1:, (j + 1) * p : (j + 2) * p] = smoothed[:-1]
                state[j] = endpoint[0] / (1 - alpha)
            past[:p] = chunk[-1]
            past[p:] = state.reshape(-1)
            residual = np.abs(
                chunk - (design @ self.beta + self.offset) - self.residual_center
            )
            innovation[a:b] = _aggregate(
                _rank_evidence(residual, self.innovation_reference)
            )
        innovation[0] = 0.0
        combined = np.maximum(level, innovation)
        return lfilter([0.2], [1.0, -0.8], combined)
