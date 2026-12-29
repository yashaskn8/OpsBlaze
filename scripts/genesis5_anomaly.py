"""Offline fixed-reference anomaly research; complete, evenly spaced numeric observations only.

A schedule is selected by blocked prediction on fitting history. Temporal integration
occurs before channel pooling. No fitting, calibration or effects occur on a query.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.evaluation.normal_subspace import _values


def _grid(x, p):
    """Pool neighboring phase cells of complete training cycles, never future query values."""
    if p == 1:
        return x[:, None, :]
    cycles = x[:len(x) // p * p].reshape(-1, p, x.shape[1])
    return np.concatenate([np.roll(cycles, j, axis=1) for j in (-1, 0, 1)], axis=0)


def _scale(x, axis):
    q10, q25, q75, q90 = np.quantile(x, [.1, .25, .75, .9], axis=axis)
    return np.maximum((q75 - q25) / 1.349, .5 * (q90 - q10) / 2.563)


def _phase(fit, periods):
    """Choose simplest template unless a richer clock reduces blocked robust loss by 5%."""
    split = 3 * len(fit) // 5
    train, check = fit[:split], fit[split:]
    support = np.maximum(_scale(train, 0), np.maximum(.01 * np.ptp(train, axis=0), 1e-12))
    selected, best = 1, np.inf
    for p in (1, *sorted(set(periods))):
        if split < 3 * p:
            continue
        center = np.median(_grid(train, p), axis=0)
        error = (check - center[np.arange(split, len(fit)) % p]) / support
        loss = float(np.minimum(np.abs(error), 5).mean())
        if loss < .95 * best:
            selected, best = p, loss
    return selected


@dataclass(frozen=True)
class Reference:
    loc: np.ndarray
    scale: np.ndarray
    constant: np.ndarray
    conditional: np.ndarray
    conditional_center: np.ndarray
    conditional_scale: np.ndarray

    def signed_levels(self, x, offset):
        ix = (np.arange(len(x)) + offset) % len(self.loc)
        delta = x - self.loc[ix]
        z = np.arcsinh(delta / self.scale[ix])
        # A digital constant has no measured noise distribution; do not invent a z-score.
        # Emit bounded novelty above representational tolerance, including a return to zero.
        tol = 32 * np.finfo(float).eps * np.maximum(1., np.abs(self.loc[0, self.constant]))
        d = delta[:, self.constant]
        z[:, self.constant] = np.where(np.abs(d) > tol, 4. * np.sign(d), 0.)
        return z

    @classmethod
    def fit(cls, history, periods):
        fit = _values(history, fit=True)
        if len(fit) < 64 or not isinstance(periods, tuple) or len(periods) > 8 or any(
            type(p) is not int or not 2 <= p <= 4096 for p in periods
        ):
            raise ValueError("need >=64 rows and bounded candidate periods in samples")
        p = _phase(fit, periods)
        grid = _grid(fit, p)
        center = np.median(grid, axis=0)
        floor = np.maximum.reduce([.15 * _scale(fit, 0), .01 * np.ptp(fit, axis=0),
                                   1e-12 * np.maximum(1, np.abs(np.median(fit, axis=0)))])
        scale = np.maximum(_scale(grid, 0), floor)
        const = np.ptp(fit, axis=0) == 0
        channels = fit.shape[1]
        model = cls(center, scale, const, np.eye(channels), np.zeros(channels), np.ones(channels))
        levels = model.signed_levels(fit, 0)
        bounded = np.clip(levels, -3., 3.)
        bounded -= np.median(bounded, axis=0)
        scatter = (bounded.T @ bounded) / len(fit)
        ridge = .1 + min(.25, channels / len(fit))
        precision = np.linalg.solve(scatter + ridge * np.eye(channels), np.eye(channels))
        coef = precision / np.diag(precision)
        cond = levels @ coef
        fields = (center, scale, const, coef, np.median(cond, axis=0), np.maximum(_scale(cond, 0), .5))
        for a in fields:
            a.setflags(write=False)
        return cls(*fields)

    def heads(self, x, offset, *, phase_only):
        z = self.signed_levels(x, offset)
        peak = np.max(np.abs(z), axis=1)
        if phase_only:
            return peak[:, None]
        heads = [peak]
        conditional = (z @ self.conditional - self.conditional_center) / self.conditional_scale
        for evidence in (z, conditional):
            sums = np.vstack([np.zeros((1, evidence.shape[1])), np.cumsum(evidence, axis=0)])
            end = np.arange(1, len(sums))
            for width in (1, 4, 16):
                begin = np.maximum(end - width, 0)
                effect = (sums[end] - sums[begin]) / np.sqrt(end - begin)[:, None]
                heads.append(np.max(np.abs(effect), axis=1))
                heads.append(np.sqrt(np.mean(effect * effect, axis=1)))
        return np.column_stack(heads[1:])  # instantaneous marginal max already occurs at width one


def _flag(scores, high, low):
    """Strict entry; two consecutive below-release readings end a spell at the second."""
    flags = np.zeros(len(scores), dtype=bool)
    active = previous_low = False
    for i, s in enumerate(scores):
        if not active:
            active = s > high
        elif s <= low and previous_low:
            active = False
        previous_low = s <= low
        flags[i] = active
    return flags


def predict(fit, cal, query, *, periods=(), phase_only=False):
    history, calibration, test = _values(fit, fit=True), _values(cal), _values(query)
    if type(phase_only) is not bool or len(calibration) < 128:
        raise ValueError("need >=128 calibration observations and boolean ablation")
    if history.shape[1] != calibration.shape[1] or test.shape[1] != history.shape[1]:
        raise ValueError("channel width differs")
    model = Reference.fit(history, periods)
    # A score for t uses at most the preceding 15 rows; no adaptive baseline update.
    def compute(head, stream, offset):
        return model.heads(np.vstack([head[-15:], stream]), offset - 15, phase_only=phase_only)[15:]

    ch = compute(history, calibration, len(history))
    split = len(ch) // 2
    med, p90 = np.quantile(ch[:split], [.5, .9], axis=0)
    spread = np.maximum(.25, p90 - med)

    def fuse(h):
        return np.max(np.arcsinh(np.maximum(h - med, 0.) / spread), axis=1)

    reference = fuse(ch[split:])
    # Keep full eight-observation blocks only for a comparable maximum distribution.
    maxima = reference[:len(reference) // 8 * 8].reshape(-1, 8).max(axis=1)
    high = float(np.quantile(maxima, .95, method="higher"))
    low = float(np.quantile(reference, .75, method="higher"))
    scores = fuse(compute(calibration, test, len(history) + len(calibration)))
    return scores, _flag(scores, high, low), {"period": len(model.loc), "entry": high, "release": low}
