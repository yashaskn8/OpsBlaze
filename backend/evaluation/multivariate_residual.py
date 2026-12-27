"""Offline causal multichannel comparison. No agent, route, or effect authority."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from backend.evaluation.causal_streaming import CausalResidualDetector

WARMUP = 48
MAX_ROWS = 50_000
MAX_CHANNELS = 32
MAX_TRAIN_CELLS = 2_000_000


def _matrix(raw: np.ndarray) -> np.ndarray:
    if not isinstance(raw, np.ndarray) or raw.ndim != 2:
        raise ValueError("need a numeric observations-by-channels array")
    n, p = raw.shape
    if not 1 <= n <= MAX_ROWS or not 2 <= p <= MAX_CHANNELS or raw.dtype.kind not in "ifu":
        raise ValueError("invalid telemetry shape or dtype")
    if not np.isfinite(raw).all() or np.any(raw > 1e100) or np.any(raw < -1e100):
        raise ValueError("sensor values must be finite with magnitude <= 1e100")
    return raw.astype(float, copy=False)


def _normal_mask(mask: np.ndarray, n: int) -> np.ndarray:
    if not isinstance(mask, np.ndarray) or mask.shape != (n,) or mask.dtype.kind != "b":
        raise ValueError("expected aligned boolean normal mask")
    return mask


def _center(x: np.ndarray) -> np.ndarray:
    return x - np.median(x[:WARMUP], axis=0)


def _whitener(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    center = np.mean(x, axis=0)
    p = x.shape[1]
    dy = x - center
    cov = dy.T @ dy / len(dy)
    target = max(float(cov.trace() / p), 1e-6)
    regularized = .9 * cov + .1 * target * np.eye(p)
    return center, np.linalg.solve(np.linalg.cholesky(regularized), np.eye(p)).T


@dataclass(frozen=True)
class MultivariateResidualModel:
    scale: np.ndarray
    transition: np.ndarray
    offset: np.ndarray
    level_center: np.ndarray
    level_whitener: np.ndarray
    innovation_center: np.ndarray
    innovation_whitener: np.ndarray

    def scores(self, values: np.ndarray) -> np.ndarray:
        """One continuous segment; scratch O(rows × channels); no future scoring."""
        x = _matrix(values)
        if x.shape[1] != self.scale.size:
            raise ValueError("channel roster differs from fit")
        warm = np.zeros(len(x))
        if len(x) <= WARMUP:
            return warm
        z = np.clip(_center(x) / self.scale, -20, 20)
        current, past = z[WARMUP:], z[WARMUP - 1:-1]
        err = current - (past @ self.transition + self.offset)

        def distance(a: np.ndarray) -> np.ndarray:
            return np.minimum(50, np.sqrt(np.mean(a * a, axis=1)))

        level = distance((current - self.level_center) @ self.level_whitener)
        innovation = distance((err - self.innovation_center) @ self.innovation_whitener)
        warm[WARMUP:] = smooth((level + innovation) / 2)
        return warm


def fit_multivariate_residual(
    segments: Sequence[tuple[np.ndarray, np.ndarray]],
) -> MultivariateResidualModel:
    """Use normal training rows only, with no lag pair crossing an exclusion."""
    if not 1 <= len(segments) <= 512:
        raise ValueError("training segment count outside bounds")
    if any(not isinstance(x, np.ndarray) for x, _ in segments):
        raise ValueError("need bounded training arrays")
    if sum(x.size for x, _ in segments) > MAX_TRAIN_CELLS:
        raise ValueError("training cell budget exceeded")
    centered: list[tuple[np.ndarray, np.ndarray]] = []
    channels = None
    for raw, mask in segments:
        x = _matrix(raw)
        normal = _normal_mask(mask, len(x))
        if channels is not None and x.shape[1] != channels:
            raise ValueError("inconsistent channel widths")
        channels = x.shape[1]
        if len(x) <= WARMUP or not np.all(normal[:WARMUP]):
            continue  # Never build a normal training anchor from labeled faults.
        centered.append((_center(x)[WARMUP - 1:], normal[WARMUP - 1:]))
    if not centered:
        raise ValueError("no uncontaminated training warmup")
    levels = np.concatenate([x[1:][ok[1:]] for x, ok in centered])
    if len(levels) < 2 * channels:
        raise ValueError("insufficient normal levels")
    median = np.median(levels, axis=0)
    scale = np.maximum(1e-9, 1.4826 * np.median(np.abs(levels - median), axis=0))
    z = np.clip(levels / scale, -20, 20)
    lagged, target = [], []
    for x, ok in centered:
        adjacent = ok[:-1] & ok[1:]
        lagged.append(np.clip(x[:-1][adjacent] / scale, -20, 20))
        target.append(np.clip(x[1:][adjacent] / scale, -20, 20))
    past, future = np.concatenate(lagged), np.concatenate(target)
    if len(past) < 2 * channels:
        raise ValueError("insufficient consecutive normal pairs")
    xp, yp = past.mean(axis=0), future.mean(axis=0)
    X, Y = past - xp, future - yp
    lhs = X.T @ X / len(X) + .01 * np.eye(channels)
    transition = np.linalg.solve(lhs, X.T @ Y / len(X))
    offset = yp - xp @ transition
    innovation = future - (past @ transition + offset)
    arrays = (scale, transition, offset, *_whitener(z), *_whitener(innovation))
    for array in arrays:
        array.setflags(write=False)
    return MultivariateResidualModel(*arrays)


def smooth(scores: np.ndarray) -> np.ndarray:
    state = 0.0
    out = np.empty(len(scores))
    for i, score in enumerate(scores):
        state = .8 * state + .2 * float(score)
        out[i] = state
    return out


def scalar_bridge(values: np.ndarray) -> np.ndarray:
    """Current scalar detector, requiring ceil(sqrt(channels)) concurrent witnesses."""
    x = _matrix(values)
    detectors = [CausalResidualDetector() for _ in range(x.shape[1])]
    rank = math.ceil(math.sqrt(x.shape[1]))
    evidence = [
        sorted((d.observe(v)[1] for d, v in zip(detectors, row, strict=True)))[-rank]
        for row in x
    ]
    return smooth(np.asarray(evidence))


def operating_point(score: np.ndarray, truth: np.ndarray) -> float:
    """Highest maximum-F1 threshold satisfying the declared 5% point FPR budget."""
    if not isinstance(score, np.ndarray) or score.ndim != 1 or not 1 <= len(score) <= MAX_TRAIN_CELLS:
        raise ValueError("expected a bounded score vector")
    if score.dtype.kind not in "fiu" or not np.isfinite(score).all() or np.any(score < 0):
        raise ValueError("expected finite nonnegative scores")
    true = _normal_mask(truth, len(score))
    pos, neg = int(true.sum()), int((~true).sum())
    if not pos or not neg:
        raise ValueError("operating point needs both classes")
    order = np.argsort(score)[::-1]
    s, y = score[order], true[order]
    ends = np.flatnonzero(np.r_[s[1:] != s[:-1], True])
    tp = np.cumsum(y, dtype=np.int64)[ends]
    fp = ends + 1 - tp
    usable = (20 * fp <= neg) & (s[ends] > 0) & (tp > 0)
    if not np.any(usable):
        return math.inf
    rows, hits = ends[usable], tp[usable]
    f1 = 2 * hits / (rows + 1 + pos)
    return float(s[rows[np.argmax(f1)]])
