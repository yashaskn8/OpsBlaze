"""Immediate same-channel onset and short recurrence evidence, research only.

One candidate score can be supported by a strong same-channel concurrence now
or two recent nonconforming observations in the *same* channel. Single isolated
moderate excursions cannot manufacture repeated support by aggregating unrelated
channels. No fixed cooldown, no claim that evidence paths are independent.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.evaluation.concordant_innovation import ConcordantInnovation
from backend.evaluation.regime_conditional import _energy


def _two_of_three(magnitude: np.ndarray) -> np.ndarray:
    # Second largest of t,t-1,t-2 (zero before the stream). The temporal
    # witness is computed per channel, before aggregation across channels.
    prior = np.zeros_like(magnitude)
    prior2 = np.zeros_like(magnitude)
    prior[1:] = magnitude[:-1]
    prior2[2:] = magnitude[:-2]
    return np.maximum.reduce((
        np.minimum(magnitude, prior),
        np.minimum(magnitude, prior2),
        np.minimum(prior, prior2),
    ))


def _raw_routes(level: np.ndarray, innovation: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    onset = _energy(np.minimum(level, innovation))
    repeat = _energy(_two_of_three(np.maximum(level, innovation)))
    return onset, repeat


@dataclass(frozen=True, slots=True)
class EarlyConfirmation:
    model: ConcordantInnovation
    onset_scale: float
    repeat_scale: float

    @classmethod
    def fit(cls, history: np.ndarray) -> EarlyConfirmation:
        model = ConcordantInnovation.fit(history)
        onset, repeat = _raw_routes(*model.channel_evidence(history))
        return cls(model, max(float(np.quantile(onset, .95)), .1),
                   max(float(np.quantile(repeat, .95)), .1))

    def scores(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        onset, repeat = _raw_routes(*self.model.channel_evidence(values))
        a, b = onset / self.onset_scale, repeat / self.repeat_scale
        # The direct route remains available for high-amplitude one-tick
        # disturbances, while repeated moderate evidence needs only 2 of 3
        # observations, not a slowly accumulating long-memory alert state.
        return a, b, np.maximum(.85 * a, b)
