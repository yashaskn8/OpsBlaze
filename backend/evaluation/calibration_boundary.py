"""Explicit empirical no-false-positive boundary; does not promise future FPR."""

from __future__ import annotations

import numpy as np


def above_normal_max(scores: np.ndarray) -> float:
    data = np.asarray(scores)
    if (
        data.ndim != 1
        or not 1 <= len(data) <= 2_000_000
        or data.dtype.kind not in "fiu"
        or not np.isfinite(data).all()
        or np.max(abs(data.astype(float))) > 1e200
    ):
        raise ValueError(
            "finite, nonempty and bounded calibration-normal scores required"
        )
    return float(np.nextafter(float(data.max()), np.inf))
