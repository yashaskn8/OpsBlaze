"""Offline anomaly scoring for one machine, without labels or routing.

Use fit-only support and a signed square root to preserve magnitudes beyond
the incumbent's clipping point. Constant training channels lack an estimated
scale and contribute zero. Changes isolated to them can therefore be missed.
"""

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.normal_subspace import _iqr, _top, _values


def predict(
    fit: np.ndarray, cal: np.ndarray, test: np.ndarray
) -> tuple[np.ndarray, np.ndarray, float]:
    """Return causal test scores, strict alert flags and calibration q99."""
    history = _values(fit, fit=True)
    calibration, query = _values(cal), _values(test)
    if history.shape[1] != calibration.shape[1] or history.shape[1] != query.shape[1]:
        raise ValueError("channel width differs from fitting history")
    span = np.ptp(history, axis=0)
    if not np.any(span):
        raise ValueError("all fitting channels are constant")
    median = np.median(history, axis=0)
    scale = np.maximum(np.maximum(_iqr(history), 0.02 * span), 1e-9)

    def score(values: np.ndarray) -> np.ndarray:
        z = (values - median) / scale
        z[:, span == 0] = 0
        level = np.sign(z) * np.sqrt(np.abs(z))
        # The leading zero delays the reference update by one observation.
        # A sustained shift can eventually be absorbed as local drift.
        prior = lfilter([0, 1 / 256], [1, -255 / 256], level, axis=0)
        current = _top(level - prior)
        smooth = lfilter([0.2], [1, -0.8], current)
        return np.maximum(0.75 * current, smooth)

    threshold = float(np.quantile(score(calibration), 0.99, method="higher"))
    scores = score(query)
    return scores, scores > threshold, threshold
