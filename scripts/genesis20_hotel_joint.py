"""Offline set hypotheses for calibrated Hotel pressure, cardinality unknown."""

from __future__ import annotations

import itertools
import warnings

import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp
from scripts.genesis20_hotel_pressure import COST, FEATURES, features, score


def temporal(ref, x):
    """Temporal co-movement after removing work growth and shared peer effects."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(ref, axis=-1)
        scale = np.maximum(
            np.maximum(np.abs(med), 0.03 * np.nanmedian(np.abs(med), axis=0)), 1e-8
        )
        d = np.arcsinh(x / scale[:, :, None]) - np.arcsinh(
            med[:, :, None] / scale[:, :, None]
        )
        d[:, list(COST), :] -= d[:, [FEATURES.index("instructions")], :]
        d -= np.nanmedian(d, axis=0, keepdims=True)
        # Remove each service's persistent shift to isolate correlated pulses.
        d -= np.nanmedian(d, axis=2, keepdims=True)
    return np.nan_to_num(np.clip(d, -20, 20)).reshape((x.shape[0], -1))


def hypotheses(ref, x, weights):
    """Enumerate all feasible sets of size at most 2 in canonical row order.

    The service candidate population is anonymous. Sets are not accepted from
    topology labels, input filenames or an expected number of faults.
    """
    if not 4 <= x.shape[0] <= 64:
        raise ValueError("unsupported service count")
    m, valid, _ = features(ref, x)
    s = score(m, valid, weights)
    # No unobservable row may disappear from the competition. A small
    # number of absent scrapes remains exploratory (not certified), because
    # all authentic development windows have some structural missing values.
    if (
        not valid.all()
        or not np.isfinite(s).all()
        or np.any(np.isfinite(ref).mean(axis=(1, 2)) < 0.90)
        or np.any(np.isfinite(x).mean(axis=(1, 2)) < 0.90)
        or np.any(np.isfinite(ref[:, 17]).mean(axis=1) < 0.5)
        or np.any(np.isfinite(x[:, 17]).mean(axis=1) < 0.5)
    ):
        return None
    n = len(s)
    signed = m[:, :20].copy()
    signed -= np.mean(signed, axis=0, keepdims=True)
    z = temporal(ref, x)

    def normalized(a):
        norm = np.linalg.norm(a, axis=-1, keepdims=True)
        return np.divide(a, norm, out=np.zeros_like(a), where=norm > 1e-12)

    p = normalized(signed)
    q = normalized(z)
    pairs = p @ p.T
    sync = q @ q.T
    subsets = [(), *((i,) for i in range(n)), *itertools.combinations(range(n), 2)]
    rows = []
    for h in subsets:
        count = len(h)
        outside = [i for i in range(n) if i not in h]
        max_other = float(np.max(s[outside]))
        if not count:
            # Zero utility is the fixed identifiable reference.
            rows.append(np.zeros(10))
            continue
        sv = s[list(h)]
        weak = min(sv)
        strong = max(sv)
        rows.append(
            np.array(
                [
                    int(count == 1),
                    int(count == 2),
                    float(sv.sum()),
                    float(weak),
                    float(strong - weak),
                    float(weak - max_other),
                    float(pairs[h[0], h[1]]) if count == 2 else 0.0,
                    float(sync[h[0], h[1]]) if count == 2 else 0.0,
                    float(weak * max(0.0, pairs[h[0], h[1]])) if count == 2 else 0.0,
                    float(weak * max(0.0, sync[h[0], h[1]])) if count == 2 else 0.0,
                ]
            )
        )
    return subsets, np.stack(rows)


def fit(rows):
    """Finite conditional set likelihood, within-placement balanced."""
    if not rows:
        raise ValueError("no observed training windows")
    groups = {}
    for table, truth, group in rows:
        if not 0 <= truth < len(table) or table.ndim != 2 or table.shape[1] != 10:
            raise ValueError("invalid training example")
        groups[group] = groups.get(group, 0) + 1
    importance = [1 / (len(groups) * groups[g]) for _, _, g in rows]
    # Fix before outcome inspection; never tune this with holdback labels.
    penalty = 0.20

    def loss(w):
        value = 0.5 * penalty * float(w @ w)
        grad = penalty * w.copy()
        for (x, y, _), a in zip(rows, importance, strict=True):
            v = x @ w
            logp = logsumexp(v)
            p = np.exp(v - logp)
            value += a * (logp - v[y])
            grad += a * (p @ x - x[y])
        return value, grad

    sol = minimize(
        loss,
        np.zeros(10),
        jac=True,
        method="L-BFGS-B",
        options={"maxiter": 200, "ftol": 1e-11, "gtol": 1e-8},
    )
    if not sol.success or not np.isfinite(sol.x).all():
        raise ValueError("uncertified fitting")
    return sol.x


def choose(ref, x, base_weights, joint_weights, *, reference_verified=True):
    """Set resolution or abstention. Caller must attest to preceding calibration.

    A known wrong or stale baseline cannot be fixed by manipulating telemetry.
    Full-observation numerical confidence is not a proof of physical causation.
    """
    if not reference_verified:
        return {"selected": None, "top1": None, "margin": None}
    if (a := hypotheses(ref, x, base_weights)) is None:
        return {"selected": None, "top1": None, "margin": None}
    hs, table = a
    w = np.asarray(joint_weights, dtype=float)
    if w.shape != (10,) or not np.isfinite(w).all():
        raise ValueError("invalid fit")
    logits = table @ w
    rank = np.argsort(logits)
    margin = float(logits[rank[-1]] - logits[rank[-2]])
    if margin <= 1e-10:
        chosen = None
    else:
        chosen = hs[rank[-1]]
    # Top-one metric from marginal membership probability; null competes but
    # its mass is not assigned to any service.
    probs = np.exp(logits - logsumexp(logits))
    marginal = np.zeros(x.shape[0])
    for h, p in zip(hs, probs, strict=True):
        for i in h:
            marginal[i] += p
    order = np.argsort(marginal)
    top = int(order[-1]) if marginal[order[-1]] - marginal[order[-2]] > 1e-10 else None
    return {"selected": chosen, "top1": top, "margin": margin}
