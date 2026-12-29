"""Offline, normal-history detector with conditional and serial innovations."""

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.normal_subspace import _iqr, _top, _values


def _centers(normal):
    """Accept two operating levels only for a strongly separated normal projection."""
    center = normal.mean(axis=0, keepdims=True)
    residual = normal - center
    _, axes = np.linalg.eigh(residual.T @ residual)
    position = residual @ axes[:, -1]
    means = np.percentile(position, (10, 90))
    for _ in range(8):
        high = position > means.mean()
        if min(high.mean(), 1 - high.mean()) < .04:
            return center
        means = np.array([position[~high].mean(), position[high].mean()])
    error = position - means[high.astype(int)]
    if error @ error >= .22 * (position @ position):
        return center
    return np.stack([normal[~high].mean(axis=0), normal[high].mean(axis=0)])


def _local(values, centers):
    if len(centers) == 1:
        return values - centers[0]
    direction = centers[1] - centers[0]
    upper = (values - centers.mean(axis=0)) @ direction > 0
    return values - centers[upper.astype(int)]


def _conditional(values):
    bounded = np.clip(values, -6, 6)
    bounded -= bounded.mean(axis=0)
    cov = bounded.T @ bounded / len(values)
    ridge = .015 + min(.25, values.shape[1] / len(values))
    precision = np.linalg.solve(cov + ridge * np.eye(len(cov)), np.eye(len(cov)))
    coefficients = precision / np.diag(precision)
    residual = values @ coefficients
    return coefficients, np.median(residual, axis=0), np.maximum(.035, _iqr(residual))


def _surprise(values, model):
    coefficients, location, spread = model
    return (values @ coefficients - location) / spread


def _events(scores, entry, immediate, release):
    """Immediate extreme entry, repeated moderate entry, hysteretic release."""
    flags = np.zeros(len(scores), dtype=bool)
    active = previous = False
    for i, value in enumerate(scores):
        above = value > entry
        active = (active and value > release) or value > immediate or (above and previous)
        flags[i] = active
        previous = above
    return flags


def predict(fit: np.ndarray, cal: np.ndarray, test: np.ndarray):
    """Score each test prefix against a frozen fit and separate calibration stream."""
    history, calibration, query = _values(fit, fit=True), _values(cal), _values(test)
    if history.shape[1] != calibration.shape[1] or history.shape[1] != query.shape[1]:
        raise ValueError("channel width differs from fitting history")
    indices = np.arange(1, len(history))
    if len(indices) > 4096:
        indices = np.sort(np.random.default_rng(1739).choice(indices, 4096, replace=False))
    sample = history[indices]
    median = np.median(sample, axis=0)
    floor = 1e-9 * np.maximum(1, np.abs(median))
    spread = np.maximum.reduce([_iqr(sample), .02 * np.ptp(sample, axis=0), floor])

    def transform(raw):
        z = (raw - median) / spread
        magnitude = np.abs(z)
        return np.sign(z) * (np.minimum(magnitude, 6) + np.log1p(np.maximum(magnitude - 6, 0)))

    normal = transform(sample)
    centers = _centers(normal)
    normal = _local(normal, centers)
    prior = _local(transform(history[indices - 1]), centers)
    # Stable per-channel serial prediction, fitted on adjacent observations.
    ar = np.clip((prior * normal).sum(axis=0) / (1 + (prior * prior).sum(axis=0)), -.98, .98)
    level_model = _conditional(normal)
    innovation_model = _conditional(normal - ar * prior)

    def components(stream):
        heads = np.empty((len(stream), 5))
        for start in range(0, len(stream), 1024):
            # Eight preceding samples provide the complete finite filter history.
            begin = max(0, start - 8)
            level = _local(transform(stream[begin:start + 1024]), centers)
            before = np.vstack([level[0], level[:-1]])
            condition = _surprise(level, level_model)
            change = _surprise(level - ar * before, innovation_model)
            persistent = lfilter(np.full(8, .125), [1.0], condition, axis=0)
            views = np.column_stack((
                _top(level), np.max(np.abs(condition), axis=1),
                np.sqrt(np.mean(condition**2, axis=1)),
                _top(change), _top(persistent),
            ))
            heads[start:start + 1024] = views[start - begin:]
        return heads

    cal_heads = components(calibration)
    center = np.median(cal_heads, axis=0)
    width = np.maximum(.1, np.quantile(cal_heads, .97, axis=0) - center)

    def fuse(heads):
        scaled = np.log1p(np.maximum((heads - center) / width, 0))
        return .7 * scaled.max(axis=1) + .3 * scaled.mean(axis=1)

    reference = fuse(cal_heads)
    release, entry, immediate = np.quantile(reference, [.97, .995, .999], method="higher")
    score = fuse(components(query))
    return score, _events(score, entry, immediate, release), float(entry)
