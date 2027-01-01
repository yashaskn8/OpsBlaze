"""Shared tie-aware rank primitives for finite telemetry, pure NumPy.

Callers handling irregular/missing samples must establish a common finite
observation roster first. Missing data is never ranked as measured evidence.
"""

from __future__ import annotations

import numpy as np


def average_ranks_1d(values: np.ndarray) -> np.ndarray:
    """Return zero-based average ranks; tied values share their mean rank."""
    values = np.asarray(values)
    if values.ndim != 1 or not np.isfinite(values).all():
        raise ValueError("ranks require a finite one-dimensional sample")
    n = len(values)
    if not n:
        return np.empty(0, dtype=float)
    order = np.argsort(values, kind="mergesort")
    arranged = values[order]
    starts = np.r_[0, np.flatnonzero(arranged[1:] != arranged[:-1]) + 1]
    ends = np.r_[starts[1:], n]
    ranks = np.empty(n, dtype=float)
    ranks[order] = np.repeat((starts + ends - 1) * 0.5, ends - starts)
    return ranks


def average_rank_correlation(data: np.ndarray) -> np.ndarray:
    """Spearman correlation of finite columns; constant has no pair evidence.

    Giving ties an ordinal rank by timestamp would turn constant or quantized
    metrics into shared chronological trends. Undefined off-diagonal
    correlations are represented as no association (0).
    """
    data = np.asarray(data)
    if data.ndim != 2 or data.shape[0] < 2 or data.shape[1] < 2:
        raise ValueError("rank correlation requires at least 2 samples and columns")
    ranks = np.column_stack(
        [average_ranks_1d(data[:, j]) for j in range(data.shape[1])]
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.nan_to_num(np.corrcoef(ranks, rowvar=False), nan=0.0)
    np.fill_diagonal(corr, 1.0)
    return corr
