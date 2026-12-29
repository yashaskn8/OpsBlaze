"""Offline multiple-change localization for aligned, complete gauge blocks.

Each supplied DAG encodes proposed influence (cause, effect), not call order.
Fit normal linear mechanisms once. Compare signed residual shifts, excess
energy and changes in dependence on each parent with whole reference blocks.
Report disagreements between graphs instead of voting on their orientations.
"""

from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

import numpy as np


@dataclass(frozen=True)
class Localization:
    selected: tuple[int, ...]
    ambiguous: tuple[int, ...]
    tail_fractions: tuple[float, ...]


def _scores(fit, blocks, target, parents):
    """One row per block. Normalize by prediction error, including fit uncertainty."""
    x = np.column_stack((np.ones(len(fit)), fit[:, parents]))
    q, r = np.linalg.qr(x)
    if np.linalg.cond(r) > 1e8:
        raise ValueError("unidentified parent effects")
    y = fit[:, target]
    beta = np.linalg.solve(r, q.T @ y)
    sigma = np.linalg.norm(y - x @ beta) / np.sqrt(len(y) - len(beta))
    if sigma < 1e-8:
        raise ValueError("insufficient independent reference variation")
    design = np.concatenate((np.ones((*blocks.shape[:2], 1)), blocks[:, :, parents]), axis=2)
    innovation = (blocks[:, :, target] - design @ beta) / sigma
    leverage = np.sum((design @ np.linalg.inv(r)) ** 2, axis=2)
    residual = innovation / np.sqrt(1 + leverage)
    # Include the intercept as a signed mean contrast. Squaring only after
    # the projection keeps a changed slope visible even at zero mean.
    norm = np.linalg.norm(design, axis=1)
    cross = np.sum(design * residual[:, :, None], axis=1)
    contrast = np.divide(cross, norm, out=np.zeros_like(cross), where=norm > 0)
    excess = (np.sum(residual**2, axis=1) - blocks.shape[1]) / np.sqrt(2 * blocks.shape[1])
    return np.maximum(np.max(np.abs(contrast), axis=1), excess)


def localize(fit, calibration, observed, graphs) -> Localization:
    """Identify candidate nodes whose mechanisms depart under every supplied graph.

    Use disjoint prior fit rows and equal-length normal calibration blocks.
    Tail fractions have a global-null rank interpretation only for exchangeable
    blocks and a prespecified graph family. They are not causal probabilities.
    """
    for a, ndim in ((fit, 2), (calibration, 3), (observed, 2)):
        if (not isinstance(a, np.ndarray) or a.ndim != ndim or a.dtype.kind not in "fiu"
                or a.size > 1_000_000 or not np.isfinite(a).all()
                or np.max(np.abs(a.astype(float, copy=False)), initial=0) > 1e30):
            raise ValueError("expected complete bounded numeric blocks")
    n, d = fit.shape
    m, width, channels = calibration.shape
    if (not 2 <= d <= 64 or not 64 <= n <= 8192 or not 19 <= m <= 256
            or not 4 <= width <= 128 or channels != d or observed.shape != (width, d)
            or not isinstance(graphs, (tuple, list)) or not 1 <= len(graphs) <= 8):
        raise ValueError("insufficient reference or incompatible shapes")

    center = fit.mean(axis=0, dtype=float)
    scale = fit.std(axis=0, dtype=float)
    if np.any(scale == 0):
        raise ValueError("constant reference channel")
    fit = (fit - center) / scale
    blocks = (np.concatenate((calibration, observed[None, ...])) - center) / scale
    if not np.all(np.abs(blocks) <= 1e8):
        raise ValueError("unsupported extrapolation")

    scores = []
    cache = {}
    for graph in graphs:
        if not isinstance(graph, (list, tuple)) or len(graph) > 8 * d:
            raise ValueError("invalid influence graph")
        parents = {i: set() for i in range(d)}
        for edge in graph:
            if (not isinstance(edge, (list, tuple)) or len(edge) != 2
                    or any(type(i) is not int or not 0 <= i < d for i in edge)):
                raise ValueError("invalid influence edge")
            parents[edge[1]].add(edge[0])
        try:
            TopologicalSorter(parents).prepare()
        except CycleError as exc:
            raise ValueError("cyclic influence graph") from exc
        columns = []
        for i, sources in parents.items():
            if len(sources) > 8:
                raise ValueError("too many parents")
            key = i, tuple(sorted(sources))
            if key not in cache:
                cache[key] = _scores(fit, blocks, *key)
            columns.append(cache[key])
        scores.append(np.column_stack(columns))

    panel = np.stack(scores)
    if not np.isfinite(panel).all():
        raise ValueError("unrepresentable mechanism contrast")
    # A shared maximum preserves the observed dependence among all channels,
    # graph hypotheses and contrasts. Ties count against a discovery.
    maxima = panel[:, :-1].max(axis=(0, 2))
    counts = 1 + (maxima[:, None, None] >= panel[:, -1]).sum(axis=0)
    hits = 20 * counts <= m + 1
    common = hits.all(axis=0)
    return Localization(
        tuple(np.flatnonzero(common).tolist()),
        tuple(np.flatnonzero(hits.any(axis=0) & ~common).tolist()),
        tuple((counts.max(axis=0) / (m + 1)).tolist()),
    )
