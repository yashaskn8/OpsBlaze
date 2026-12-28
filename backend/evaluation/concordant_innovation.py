"""Causal same-channel onset corroboration plus sustained level evidence.

Research comparator: exact coincidence across marginal level and predictive
innovation is not independent statistical evidence, but can avoid crediting
unrelated channel excursions as one corroborated onset. No label/authority.
A persistent level path remains available because a true fault need not have
a large instantaneous prediction residual.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.regime_conditional import _energy, _fit_conditional, _matrix, _scale

_BLOCK = 2048


def _heads(level: np.ndarray, innovation: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Same-channel conjunction for shock; one separate causal level path."""
    # Inputs are normalized magnitude maps with equal shape and fixed reference.
    # Conjoining after aggregating would spuriously join unrelated channels.
    level_path = lfilter([.20], [1., -.80], _energy(level))
    innovation_path = _energy(innovation)
    onset = _energy(np.minimum(level, innovation))
    joint = np.maximum(onset, level_path)
    return level_path, innovation_path, joint


@dataclass(frozen=True, slots=True)
class ConcordantInnovation:
    median: np.ndarray
    scale: np.ndarray
    level_center: np.ndarray
    coefficient: np.ndarray
    innovation_center: np.ndarray
    innovation_scale: np.ndarray
    conditional_center: np.ndarray
    conditional_transform: np.ndarray
    level_normalizer: np.ndarray
    innovation_normalizer: np.ndarray

    @classmethod
    def fit(cls, history: np.ndarray) -> ConcordantInnovation:
        x = _matrix(history, fitting=True)
        median, scale = np.median(x, axis=0), _scale(x)
        z = np.arcsinh((x - median) / scale)
        center = np.median(z, axis=0)
        centered = z - center
        a, b = np.clip(centered[:-1], -5., 5.), np.clip(centered[1:], -5., 5.)
        # Diagonal AR avoids dense multichannel prediction fitting and keeps
        # bounded memory. Shrink near-flat channels and prevent unstable lag use.
        coefficient = np.clip(np.mean(a * b, axis=0) / (np.mean(a * a, axis=0) + .05), -.95, .95)
        residual = centered[1:] - coefficient * centered[:-1]
        innovation_center = np.median(residual, axis=0)
        innovation_scale = np.maximum(_scale(residual), .05)
        conditional_center, conditional_transform = _fit_conditional(residual)
        level_normalizer = np.maximum(np.quantile(np.abs(centered), .95, axis=0), .1)
        innovation_magnitude = np.maximum(
            np.abs(residual - innovation_center) / innovation_scale,
            np.abs((residual - conditional_center) @ conditional_transform),
        )
        innovation_normalizer = np.maximum(np.quantile(innovation_magnitude, .95, axis=0), .1)
        arrays = (median, scale, center, coefficient, innovation_center, innovation_scale,
                  conditional_center, conditional_transform, level_normalizer, innovation_normalizer)
        for v in arrays:
            v.setflags(write=False)
        return cls(*arrays)

    def channel_evidence(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Expose the same causal level and innovation maps for separate experiments."""
        x = _matrix(values)
        p = self.median.size
        if x.shape[1] != p:
            raise ValueError("channel width differs from fitted normal reference")
        previous = np.zeros(p)
        level, innovation = np.empty((len(x), p)), np.empty((len(x), p))
        for start in range(0, len(x), _BLOCK):
            end = min(start + _BLOCK, len(x))
            z = np.arcsinh((x[start:end] - self.median) / self.scale) - self.level_center
            lag = np.vstack([previous, z[:-1]])
            residual = z - lag * self.coefficient
            # Independent segment first predecessor is the normal origin,
            # never an observation after t. Subsequent blocks preserve lag.
            previous = z[-1].copy()
            level[start:end] = np.log1p(np.abs(z) / self.level_normalizer)
            magnitude = np.maximum(
                np.abs(residual - self.innovation_center) / self.innovation_scale,
                np.abs((residual - self.conditional_center) @ self.conditional_transform),
            )
            innovation[start:end] = np.log1p(magnitude / self.innovation_normalizer)
        return level, innovation

    def scores(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return _heads(*self.channel_evidence(values))
