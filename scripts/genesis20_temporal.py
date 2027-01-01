"""Offline local dynamic-equation profiling for conditional lag hypotheses.

A sensor's incoming transfer identifies an apparent memory; downstream equations
test whether that memory propagates. Structural and measurement explanations are
never certificates. Missing observations are not filled or time-compressed.
"""

from dataclasses import dataclass
from functools import lru_cache, partial
import numpy as np
from scipy.optimize import minimize_scalar
from scripts.genesis18_innovation import contrast, innovations
from scripts.genesis18_sparse_delay import screen_pairs
from scripts.genesis19_temporal import temporal_hypotheses


@dataclass(frozen=True)
class LocalProfile:
    edge_lags: frozenset
    status: str
    inherited_joint_windows: int
    comparisons: tuple = ()


def _lag_views(x, stamps, period, span):
    """Map exact clock endpoints. A dropped tick cannot compress later lags."""
    n = len(x)
    stamp = (
        np.arange(n, dtype=float) if stamps is None else np.asarray(stamps, dtype=float)
    )
    unit = 1.0 if stamps is None else period
    origin = stamp - stamp[0]
    views = [x]
    for k in range(1, span + 1):
        out = np.full_like(x, np.nan)
        wanted = origin - k * unit
        right = np.searchsorted(origin, wanted)
        for loc in (right - 1, right):
            ix = np.flatnonzero((loc >= 0) & (loc < np.arange(n)))
            ix = ix[np.abs(wanted[ix] - origin[loc[ix]]) <= 1e-8 * unit]
            out[ix] = x[loc[ix]]
        views.append(out)
    return views


def _clock_innovations(h, order):
    """The XVIII AR-noise/state competition, but with explicit clock-aligned lags."""
    y = h[0][order:]
    yz = h[1][order:]
    d = y.shape[1]
    z = np.column_stack(h[1 : order + 1])[order:]
    zp = np.column_stack(h[2 : order + 2])[order:]
    scores = screen_pairs(z, y)
    result = set()
    for v in range(d):
        ids = np.flatnonzero((scores[:, v] >= 3) & (np.arange(order * d) % d != v))
        if not len(ids):
            continue
        ids = ids[np.argsort(-scores[ids, v], kind="stable")[:12]]
        a, b = z[:, ids], zp[:, ids]
        ok = (
            np.isfinite(y[:, v])
            & np.isfinite(yz[:, v])
            & np.isfinite(a).all(axis=1)
            & np.isfinite(b).all(axis=1)
        )
        if ok.sum() < max(40, 5 * len(ids)):
            continue
        selected = contrast(y[ok, v], yz[ok, v], a[ok], b[ok])
        result.update((int(k % d), v, int(k // d + 1)) for k in ids[selected])
    return frozenset(result)


def _support(g):
    return frozenset((int(u), int(v), int(k)) for u, v, k in g)


def _thin(edges, central):
    # A sensor polynomial can add adjacent apparent lags. Keep the earliest
    # lag in consecutive runs, retaining other lags. Competes against the
    # uncompressed support; repetitions unrelated to this sensor are intact.
    return frozenset(
        (u, v, k)
        for u, v, k in edges
        if not (central in (u, v) and (u, v, k - 1) in edges)
    )


def _profile(clock, response, support, focal, phi, bound):
    """Profile AR(1) disturbances using exact local lag pairs.

    The Gram matrix is computed once over observed current/previous predictor
    and response pairs. Nonlinear nuisance estimation uses variable projection:
    exact conditional least squares of all input weights at every AR pole.
    """
    ix = sorted(support)
    h = clock
    y = (
        h[0][:, response] - phi * h[1][:, response]
        if focal == response
        else h[0][:, response]
    )
    yp = (
        h[1][:, response] - phi * h[2][:, response]
        if focal == response
        else h[1][:, response]
    )

    def column(s, k):
        return h[k][:, s] - phi * h[k + 1][:, s] if s == focal else h[k][:, s]

    a = np.column_stack([y, *[column(s, k) for s, k in ix]])
    b = np.column_stack([yp, *[column(s, k + 1) for s, k in ix]])
    mask = bound & np.isfinite(a).all(axis=1) & np.isfinite(b).all(axis=1)
    n = int(mask.sum())
    if n < max(64, 8 * (len(ix) + 2)):
        return None
    a, b = a[mask], b[mask]
    a, b = a - a.mean(axis=0), b - b.mean(axis=0)
    aa, bb, ab = a.T @ a, b.T @ b, a.T @ b
    ab = ab + ab.T

    def objective(r):
        g = aa - r * ab + r * r * bb
        if g[0, 0] < 1e-12:
            return float("inf")
        if not ix:
            return g[0, 0]
        gxx = g[1:, 1:]
        if np.linalg.cond(gxx) > 1e8:
            return float("inf")
        return max(g[0, 0] - g[1:, 0] @ np.linalg.solve(gxx, g[1:, 0]), 1e-12)

    options = [(objective(0), 0.0)]
    fit = minimize_scalar(
        objective, bounds=(-0.93, 0.93), method="bounded", options={"xatol": 0.01}
    )
    if fit.success:
        options.append((fit.fun, fit.x))
    criteria = [
        n * np.log(max(rss, 1e-12) / n) + bool(r) * np.log(n) for rss, r in options
    ]
    return min(criteria) + len(ix) * (
        np.log(n) + 2 * np.log(max(2, h[0].shape[1] - 1))
    ), n


def _local_search(h, base, observed, order):
    # Competing head/chain models use exactly the same target-specific rows.
    # Exclude confounded generalizations: the index is a temporal candidate,
    # not an identified parent. Never grant safety if measurements are missing.
    candidates = []
    for j in range(h[0].shape[1]):
        ins = {u for u, v, k in base if v == j}
        outs = {v for u, v, k in base if u == j}
        if not ins or not outs:
            continue
        targets = sorted({j} | outs)
        thinned = _thin(base, j)
        supports = list(dict.fromkeys([base, thinned, _thin(observed, j)]))
        # The unfiltered reference may have genuine physical persistence at j,
        # and the alternatives share the same explanatory capacity there:
        # physical mode gets its own unrestricted pole just like sensor mode.
        # Estimate the central memory on each source-aligned incoming support.
        # Refit the entire observation equation on the inverted series to let
        # alternate support appear; no selected graph supplies run-time labels.
        proposals = {}
        for g in supports.copy():
            sf = tuple(sorted((u, k) for u, v, k in g if v == j))
            if sf in proposals:
                continue
            common = np.isfinite(h[2][:, j])

            def preliminary(f, target=j, inputs=sf, mask=common):
                val = _profile(h, target, inputs, target, f, mask)
                return np.inf if val is None else val[0]

            fit = minimize_scalar(
                preliminary,
                bounds=(-0.9, 0.9),
                method="bounded",
                options={"xatol": 0.015},
            )
            if not fit.success or not np.isfinite(fit.fun) or abs(fit.x) < 0.05:
                continue
            proposals[sf] = fit.x
            inverted = [a.copy() for a in h[:-1]]
            for k, a in enumerate(inverted):
                a[:, j] -= fit.x * h[k + 1][:, j]
            proposed = _clock_innovations(inverted, order)
            gnew = frozenset(e for e in base if e[1] not in targets) | frozenset(
                e for e in proposed if e[1] in targets
            )
            if gnew not in supports:
                supports.append(gnew)
        rows = {}
        guards = {}
        for v in targets:
            ss = sorted({(u, k) for g in supports for u, w, k in g if w == v})
            mask = np.isfinite(h[0][:, v]) & np.isfinite(h[1][:, v])
            if v == j:
                mask &= np.isfinite(h[2][:, v])
            for u, k in ss:
                mask &= np.isfinite(h[k][:, u]) & np.isfinite(h[k + 1][:, u])
                if u == j:
                    mask &= np.isfinite(h[k + 2][:, u])
            guards[v] = mask
        for g in supports:
            for v in targets:
                s = tuple(sorted((u, k) for u, w, k in g if w == v))
                rows[v, g] = s

        @lru_cache(maxsize=1536)
        def score(v, s, role, phi, *, masks=guards):
            ans = _profile(h, v, s, role, phi, masks[v])
            return float("inf") if ans is None else ans[0]

        for g in supports:
            sf = rows[j, g]
            # Apparent incoming memory estimated independently of downstream
            # scoring. Continuous optimization, not a fixture-specific pole.
            fit = minimize_scalar(
                partial(score, j, sf, j),
                bounds=(-0.9, 0.9),
                method="bounded",
                options={"xatol": 0.015},
            )
            if not fit.success or abs(fit.x) < 0.05 or not np.isfinite(fit.fun):
                continue
            f = float(fit.x)
            ni = int(guards[j].sum())
            null_input = score(j, sf, -1, 0.0)
            if ni < 64 or null_input - fit.fun < 0:
                continue
            # Matched input support. Strongly prefer filtering only when
            # downstream propagation also supports the inverse response,
            # not merely because the central signal has autocorrelation.
            raw = {v: score(v, rows[v, g], -1, 0.0) for v in targets if v != j}
            inv = {v: score(v, rows[v, g], j, f) for v in targets if v != j}
            gain = sum(raw.values()) - sum(inv.values())
            if not np.isfinite(gain) or gain <= np.log(max(ni, 2)) + 2 * np.log(
                len(targets)
            ):
                continue

            children = tuple((v, rows[v, g]) for v in targets if v != j)

            def network(q, target=j, inputs=sf, downstream=children, cost=score):
                return cost(target, inputs, target, q) + sum(
                    cost(v, sv, target, q) for v, sv in downstream
                )

            # Jointly refine the incoming estimate using the outgoing channel(s)
            # with exactly matched observed rows in every local comparison.
            lo, hi = max(-0.95, f - 0.30), min(0.95, f + 0.30)
            joint = minimize_scalar(
                network, bounds=(lo, hi), method="bounded", options={"xatol": 0.01}
            )
            if joint.success and joint.fun <= network(f):
                f = float(joint.x)
            candidate = network(f) + np.log(ni)
            # Compare against unchanged graph including a physical-state
            # alternative with the same apparent memory at the center.
            s0 = rows[j, base]
            ref_fit = minimize_scalar(
                partial(score, j, s0, j),
                bounds=(-0.9, 0.9),
                method="bounded",
                options={"xatol": 0.015},
            )
            ref_input = min(score(j, s0, -1, 0.0), ref_fit.fun + np.log(ni))
            ref = ref_input + sum(
                score(v, rows[v, base], -1, 0.0) for v in targets if v != j
            )
            benefit = ref - candidate
            if np.isfinite(benefit) and benefit > np.log(ni) + 2 * np.log(
                h[0].shape[1]
            ):
                new = frozenset(e for e in base if e[1] not in targets) | frozenset(
                    e for e in g if e[1] in targets
                )
                candidates.append((benefit, j, f, new, gain, ni))
    if not candidates:
        return base, ()
    best = max(candidates, key=lambda a: a[0])
    return best[3], ((best[1], best[2], best[0], best[4], best[5]),)


def matched_hypotheses(x, order=6, timestamps=None, *, sample_period=1.0):
    """Research-only temporal graphs; end-to-end causal identity is unresolved.

    Never insert estimates across dropped timestamps. Local evidence is unavailable
    when selected source, response or their aligned lagged values are missing.
    """
    x = np.asarray(x, dtype=float)
    ref = temporal_hypotheses(
        x, order, timestamps=timestamps, sample_period=sample_period
    )
    if ref.status not in (
        "insufficient_joint_windows",
        "observational_hypothesis_only",
    ):
        return LocalProfile(frozenset(), ref.status, ref.valid_windows)
    if len(x) < order + 42:
        return LocalProfile(
            frozenset(), "insufficient_local_observations", ref.valid_windows
        )
    h = _lag_views(x, timestamps, sample_period, order + 2)
    if not np.any(np.isfinite(h[1])):
        return LocalProfile(
            frozenset(), "insufficient_local_observations", ref.valid_windows
        )
    # Same number of monitored channels; for dropped timestamps, the nuisance
    # fit uses observed clock endpoints, not padded or compressed rows.
    observed = (
        _support(innovations(x, order))
        if timestamps is None
        else _clock_innovations(h, order)
    )
    base = (
        observed
        if ref.status == "insufficient_joint_windows"
        else _support(ref.edge_lags)
    )
    found, receipts = _local_search(h, base, observed, order)
    return LocalProfile(
        found,
        "observational_hypothesis_only"
        if (observed or ref.status == "observational_hypothesis_only")
        else "insufficient_local_observations",
        ref.valid_windows,
        receipts,
    )
