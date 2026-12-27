"""Strict vector contracts for offline binary evaluation; no label coercion."""

import numpy as np


def binary_vectors(actual, predicted):
    a, p = np.asarray(actual), np.asarray(predicted)
    if a.ndim != 1 or p.ndim != 1 or a.shape != p.shape:
        raise ValueError(
            "labels and predictions must have identical one-dimensional shape"
        )
    for values in (a, p):
        if values.size and (
            values.dtype.kind not in "biu" or not np.all((values == 0) | (values == 1))
        ):
            raise ValueError("explicit binary integer or boolean observations required")
    return a, p


def finite_scores(scores, expected):
    values = np.asarray(scores)
    if (
        values.ndim != 1
        or len(values) != expected
        or values.dtype.kind not in "uif"
        or not np.isfinite(values).all()
    ):
        raise ValueError("one finite numeric score per observation required")
    return values
