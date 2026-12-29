"""Offline detection of sparse changes to conditional location, slope or scale.

Use only normal fit rows to decide whether a parent needs curvature. Combine
bounded signed score projections and a two-sided scale contrast. Calibrate
against whole held-out normal blocks. Supplied graphs are hypotheses, never
inferred from service call order. A tail rank has no causal interpretation.
"""

from graphlib import CycleError, TopologicalSorter

import numpy as np

from scripts.genesis3_mechanism import Localization


def _basis(x):
    return np.concatenate((np.ones((*x.shape[:-1], 1)), x), axis=-1)


def _contrast(fit, blocks, target, parents):
    """Each potential change affects a single coefficient or the noise scale."""
    x, y = _basis(fit[:, parents]), fit[:, target]
    z = _basis(blocks[..., parents])
    q, r = np.linalg.qr(x)
    if np.linalg.cond(r) > 1e8:
        raise ValueError("unidentified parent model")
    residual = y - q @ (q.T @ y)
    # Screen additive curvature on historical rows only. BIC penalizes each
    # added coefficient. Retain the linear fit for a redundant quadratic basis.
    if parents:
        expanded = np.column_stack((x, x[:, 1:] ** 2))
        basis, triangular = np.linalg.qr(expanded)
        if np.linalg.cond(triangular) <= 1e8:
            alt = y - basis @ (basis.T @ y)
            if alt @ alt * len(y) ** (len(parents) / len(y)) < residual @ residual:
                q, r, residual = basis, triangular, alt
                z = np.concatenate((z, z[..., 1:] ** 2), axis=-1)
    sigma = np.linalg.norm(residual) / np.sqrt(len(y) - len(r))
    if sigma < 1e-8:
        raise ValueError("degenerate mechanism")
    beta = np.linalg.solve(r, q.T @ y)
    # Bound both the response and parent instruments so one bad reading
    # cannot dominate a whole block. Fit errors are shared across its rows.
    error = np.clip((blocks[..., target] - z @ beta) / sigma, -3, 3)
    reference = np.clip(residual / sigma, -3, 3)
    instruments = np.clip(z, -3, 3)
    projected = instruments.swapaxes(1, 2) @ (z @ np.linalg.inv(r))
    variance = np.sum(instruments**2, axis=1) + np.sum(projected**2, axis=2)
    cross = np.sum((error - reference.mean())[..., None] * instruments, axis=1)
    signed = np.divide(
        cross, np.sqrt(variance), out=np.zeros_like(cross), where=variance > 0
    )
    signed /= max(reference.std(), 1e-8)
    # Absolute deviations see both an increase in noise and a stuck sensor.
    amplitude = np.abs(reference)
    spread = (np.abs(error).mean(axis=1) - amplitude.mean()) / max(
        amplitude.std(), 1e-8
    )
    spread /= np.sqrt(1 / blocks.shape[1] + 1 / len(y))
    # A sparse mixture of one-dimensional Gaussian score alternatives.
    # These are ranking statistics. Calibration below uses no Gaussian cutoff.
    scores = np.column_stack((signed, spread))
    return np.logaddexp.reduce(0.5 * scores**2, axis=1) - np.log(scores.shape[1])


def localize(fit, calibration, observed, graphs) -> Localization:
    """Return agreement and ambiguity at a 5% exchangeable global-null rank."""
    for a, ndim in ((fit, 2), (calibration, 3), (observed, 2)):
        if (
            not isinstance(a, np.ndarray)
            or a.ndim != ndim
            or a.dtype.kind not in "fiu"
            or a.size > 1_000_000
            or not np.isfinite(a).all()
            or np.max(np.abs(a.astype(float, copy=False)), initial=0) > 1e30
        ):
            raise ValueError("expected complete bounded numeric blocks")
    n, d = fit.shape
    m, width, channels = calibration.shape
    if (
        not 2 <= d <= 64
        or not 64 <= n <= 8192
        or not 19 <= m <= 256
        or not 4 <= width <= 128
        or channels != d
        or observed.shape != (width, d)
        or not isinstance(graphs, (tuple, list))
        or not 1 <= len(graphs) <= 8
    ):
        raise ValueError("incompatible shapes or graph count")
    scale = fit.std(axis=0, dtype=float)
    if np.any(scale == 0):
        raise ValueError("constant reference channel")
    center = fit.mean(axis=0, dtype=float)
    fit = (fit - center) / scale
    blocks = (np.concatenate((calibration, observed[None])) - center) / scale
    if np.any(np.abs(blocks) > 1e8):
        raise ValueError("unsupported extrapolation")

    hypotheses, cache = [], {}
    for graph in graphs:
        if not isinstance(graph, (tuple, list)) or len(graph) > 8 * d:
            raise ValueError("invalid influence graph")
        parents = {i: set() for i in range(d)}
        for edge in graph:
            if (
                not isinstance(edge, (tuple, list))
                or len(edge) != 2
                or any(type(i) is not int or not 0 <= i < d for i in edge)
            ):
                raise ValueError("invalid influence edge")
            parents[edge[1]].add(edge[0])
        try:
            TopologicalSorter(parents).prepare()
        except CycleError as exc:
            raise ValueError("cyclic influence graph") from exc
        columns = []
        for i, nodes in parents.items():
            if len(nodes) > 8:
                raise ValueError("too many parents")
            key = i, tuple(sorted(nodes))
            if key not in cache:
                cache[key] = _contrast(fit, blocks, *key)
            columns.append(cache[key])
        hypotheses.append(np.column_stack(columns))
    panel = np.stack(hypotheses)
    if not np.isfinite(panel).all():
        raise ValueError("nonfinite contrast")
    maxima = panel[:, :-1].max(axis=(0, 2))
    ranks = 1 + (maxima[:, None, None] >= panel[:, -1]).sum(axis=0)
    hits = 20 * ranks <= m + 1
    common = hits.all(axis=0)
    return Localization(
        tuple(np.flatnonzero(common).tolist()),
        tuple(np.flatnonzero(hits.any(axis=0) & ~common).tolist()),
        tuple((ranks.max(axis=0) / (m + 1)).tolist()),
    )
