"""Research-only nonlinear joint support using past measurements; never an action authority."""
from __future__ import annotations

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.normal_subspace import NormalSubspace, _values


def _trailing_mean(values: np.ndarray, width: int = 8) -> np.ndarray:
    # Partial windows at stream start use the actual number observed.
    offsets = np.arange(1, len(values) + 1)
    starts = np.maximum(offsets - width, 0)
    sums = np.vstack((np.zeros((1, values.shape[1])), np.cumsum(values, axis=0)))
    return (sums[offsets] - sums[starts]) / (offsets - starts)[:, None]


def past_view(values: np.ndarray, control: NormalSubspace) -> np.ndarray:
    x = _values(values)
    if x.shape[1] != len(control.median):
        raise ValueError("source channel schema changed")
    z = np.clip((x - control.median) / control.scale, -8, 8)
    # Motion uses only genuine adjacent measurements (no fabricated lagged first row).
    activity = np.zeros_like(z)
    if len(z) > 1:
        activity[1:] = _trailing_mean(np.abs(np.diff(z, axis=0)))
    return np.column_stack((z, _trailing_mean(z), activity)).astype(np.float32)


def fit_isolation(values: np.ndarray, control: NormalSubspace):
    from sklearn.ensemble import IsolationForest  # optional evaluation-only dependency

    if len(values) < 256:
        raise ValueError("at least 256 fitting measurements required")
    return IsolationForest(
        n_estimators=100, max_samples=256, random_state=2026, n_jobs=1,
        bootstrap=False, contamination="auto",
    ).fit(past_view(values, control))


def isolation_scores(values: np.ndarray, control: NormalSubspace, forest) -> np.ndarray:
    scores = -forest.score_samples(past_view(values, control))
    return lfilter([0.2], [1, -0.8], scores)
