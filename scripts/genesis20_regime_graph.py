"""Research-only joint spectral ranking across prespecified time segments.

Two chronological halves preserve the possibility of changing disturbances.
The observed process, sample clocks and stable direct mechanism are assumed,
not inferred. A ranked edge is not a certified cause.
"""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from scripts.genesis18_innovation import innovations
from scripts.genesis20_spectral_graph import _residual
from scripts.genesis20_spectral_graph import infer as spectral


def _summaries(y, d, phase):
    n = len(y)
    freq = np.fft.rfftfreq(n)[1:]
    w = np.full(len(freq), 2.0)
    if n % 2 == 0:
        w[-1] = 1.0
    du, dv = (np.fft.rfft(y, axis=0)[1:] / np.sqrt(n)).T
    dx = np.fft.rfft(d, axis=0)[1:] / np.sqrt(n)
    return np.cos(2 * np.pi * freq), np.exp(2j * np.pi * freq * phase), w, du, dv, dx


def _term(summary, a, b, va, vb, h, f, g, beta, shared):
    cos, ph, w, du, dv, dx = summary
    Da, Db = 1 + a * a - 2 * a * cos, 1 + b * b - 2 * b * cos
    A, B = va / Da, vb / Db
    C = np.zeros_like(ph)
    if shared:
        H = 1 / (1 + h * h - 2 * h * cos)
        A = A + f * f * H
        B = B + g * g * H
        C = f * g * H * ph
    v = dv - dx @ beta if len(beta) else dv
    hu, hv = abs(du) ** 2, abs(v) ** 2
    hc = du * v.conj()
    det = np.maximum(A * B - abs(C) ** 2, 1e-10)
    inv = 1 / det
    q = (B * hu + A * hv - 2 * (C.conj() * hc).real) * inv
    s = w * inv
    ga = s * (B * (1 - q) + hv)
    gb = s * (A * (1 - q) + hu)
    gc = -2 * s * (C * (1 - q) + hc)
    grad = [
        ga @ (2 * va * (cos - a) / Da**2),
        gb @ (2 * vb * (cos - b) / Db**2),
        ga @ (1 / Da),
        gb @ (1 / Db),
    ]
    if shared:
        cross = (gc.conj() * ph).real
        grad.extend(
            [
                (ga * f * f + gb * g * g + cross * f * g) @ (2 * (cos - h) * H**2),
                (2 * f * ga + g * cross) @ H,
                (2 * g * gb + f * cross) @ H,
            ]
        )
    # Candidate coefficients are constrained to be the same across both windows.
    r = (A * v - C.conj() * du) * s
    bg = -2 * (dx.conj().T @ r).real if len(beta) else np.zeros(0)
    return float(w @ (np.log(det) + q)), np.array(grad), bg


def _fit(panels, phases, shared, vary):
    p = panels[0][1].shape[1]
    m = 7 if shared else 4
    n = sum(len(y) for y, d in panels)
    seeds = []
    coef = (
        np.linalg.lstsq(
            np.concatenate([d for y, d in panels]),
            np.concatenate([y[:, 1] for y, d in panels]),
            rcond=None,
        )[0]
        if p
        else np.zeros(0)
    )
    for (y, d), phase in zip(panels, phases, strict=True):
        r = y.copy()
        if p:
            r[:, 1] -= d @ coef
        ar = np.clip(
            np.sum(r[1:] * r[:-1], axis=0)
            / np.maximum(np.sum(r[:-1] ** 2, axis=0), 1e-10),
            -0.9,
            0.9,
        )
        var = np.maximum(np.var(r[1:] - r[:-1] * ar, axis=0), 0.03)
        seed = [*ar, *var]
        if shared:
            i = np.arange(max(0, phase), min(len(r), len(r) + phase))
            cov = float(np.mean(r[i - phase, 0] * r[i, 1]))
            size = max(0.13, min(0.9, np.sqrt(abs(cov))))
            seed.extend([0.0, size, np.copysign(size, cov)])
        seeds.append(np.array(seed))
    params = seeds if vary else [np.mean(seeds, axis=0)]
    bounds = [(-0.95, 0.95)] * 2 + [(0.005, 10.0)] * 2
    if shared:
        bounds += [(-0.95, 0.95), (0.001, 4.0), (-4.0, 4.0)]
    bounds *= len(params)
    bounds += [(-4.0, 4.0)] * p
    data = [
        _summaries(y, d, phase) for (y, d), phase in zip(panels, phases, strict=True)
    ]

    def obj(theta):
        grad = np.zeros_like(theta)
        loss = 0.0
        beta = theta[-p:] if p else np.zeros(0)
        for i, summary in enumerate(data):
            start = m * i if vary else 0
            block = theta[start : start + m]
            a, b, va, vb = block[:4]
            h, f, g = block[4:] if shared else (0, 0, 0)
            value, local, bg = _term(summary, a, b, va, vb, h, f, g, beta, shared)
            loss += value
            grad[start : start + m] += local
            if p:
                grad[-p:] += bg
        return loss / n, grad / n

    best = float("inf")
    for h in (-0.45, 0.45) if shared else (0.0,):
        init = [v.copy() for v in params]
        if shared:
            for v in init:
                v[4] = h
        candidate = minimize(
            obj,
            np.concatenate([*init, coef]),
            jac=True,
            method="L-BFGS-B",
            bounds=bounds,
            options={"maxiter": 100, "ftol": 1e-8},
        )
        if candidate.success and np.isfinite(candidate.fun):
            best = min(best, n * candidate.fun + len(candidate.x) * np.log(n))
    return best


def _pair(segs, u, v, candidates, order):
    panels = []
    lags = {}
    for i, j, k in sorted(candidates):
        if {i, j} == {u, v}:
            lags.setdefault(j, []).append(k)
    for x in segs:
        t = np.arange(2 * order, len(x))
        uv = []
        for node, other in ((u, v), (v, u)):
            parents = [
                (i, k) for i, j, k in sorted(candidates) if j == node and i != other
            ]
            nuisance = (
                np.column_stack([x[t - k, i] for i, k in parents])
                if parents
                else np.empty((len(t), 0))
            )
            vectors = (
                np.column_stack([x[t - k, other] for k in lags.get(node, [])])
                if node in lags
                else np.empty((len(t), 0))
            )
            uv.append(_residual(np.column_stack([x[t, node], vectors]), nuisance))
        panels.append((np.column_stack([a[:, 0] for a in uv]), uv))

    def phase(y):
        ii = np.arange(order, len(y) - order)
        candidates = np.arange(-order, order + 1)
        return int(
            candidates[np.argmax([abs(y[ii - p, 0] @ y[ii, 1]) for p in candidates])]
        )

    phases = [phase(y) for y, d in panels]
    common = phase(np.concatenate([y for y, d in panels]))
    loss = []
    for target in (None, u, v):
        if target is not None and target not in lags:
            continue
        k = 0 if target == u else 1
        trial = []
        for y, uv in panels:
            if target is None:
                trial.append((y, np.empty((len(y), 0))))
            else:
                trial.append((y[:, ::-1] if k == 0 else y, uv[k][:, 1:]))
        arcs = frozenset(
            (v if target == u else u, target, z) for z in lags.get(target, [])
        )
        for shared in (False, True):
            for vary in (False, True):
                pp = phases if vary else [common, common]
                if target == u:
                    pp = [-p for p in pp]
                bic = _fit(trial, pp, shared, vary)
                loss.append((bic, arcs))
    ok = [(cost, arcs) for cost, arcs in loss if np.isfinite(cost)]
    if not ok:
        return {e for e in candidates if {e[0], e[1]} == {u, v}}
    return min(ok, key=lambda v: v[0])[1]


@dataclass(frozen=True)
class RegimeRanking:
    common_graph: frozenset[tuple[int, int, int]]
    pooled_spectral: frozenset[tuple[int, int, int]]
    segment_graphs: tuple[frozenset[tuple[int, int, int]], ...]
    screened_alternatives: frozenset[tuple[int, int, int]]
    certified: bool = False


def rank(x, order=6):
    """Keep all competing regimes. A common graph is one ranked hypothesis only."""
    x = np.asarray(x, dtype=float)
    if x.ndim != 2 or type(order) is not int or not 1 <= order <= 12:
        raise ValueError(
            "time-by-channel numeric matrix and positive bounded order required"
        )
    pooled = spectral(x, order)
    g = innovations(x, order)
    if len(x) < max(420, 50 * order) or not np.isfinite(x).all() or x.shape[1] > 10:
        return RegimeRanking(frozenset(pooled), frozenset(pooled), (), frozenset(g))
    splits = np.array_split(x, 2)
    blocks = [frozenset(innovations(seg, order)) for seg in splits]
    screen = g.union(*blocks)
    s = x.std(axis=0)
    x = (x - x.mean(axis=0)) / np.where(s > 1e-12, s, 1.0)
    segs = np.array_split(x, 2)
    result = set()
    for u, v in sorted({tuple(sorted((a, b))) for a, b, k in screen}):
        result.update(_pair(segs, u, v, screen, order))
    return RegimeRanking(
        frozenset(result), frozenset(pooled), tuple(blocks), frozenset(screen)
    )


def infer(x, order=6):
    return set(rank(x, order).common_graph)
