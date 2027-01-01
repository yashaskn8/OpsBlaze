"""Offline calibrated-state and replicate-driver lag ranking, not causal proof."""

from dataclasses import dataclass
import numpy as np
from scipy.optimize import minimize_scalar

from scripts.genesis20_temporal import _lag_views, matched_hypotheses
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_paired import _aligned, _clock


@dataclass(frozen=True)
class Unified:
    edge_lags: frozenset
    status: str
    adjusted_targets: tuple = ()
    unresolved_targets: tuple = ()
    derived_counts: tuple = ()
    target_receipts: tuple = ()


def _cov(u, v, pu, pv, min_count):
    """Cross-centered covariance on moment-specific actual row intersections.

    Pairwise masks are identical for all four polynomial terms. The resulting
    matrix need not be PSD at finite sample size. Requires noninformative
    recording and stable second moments; not an arbitrary missingness model.
    """
    ma = np.isfinite(u) & np.isfinite(pu)
    mb = np.isfinite(v) & np.isfinite(pv)
    a = ma.astype(float)
    b = mb.astype(float)
    count = a.T @ b
    if np.min(count) < min_count:
        return None
    U = [np.where(ma, z, 0.0) for z in (u, pu)]
    V = [np.where(mb, z, 0.0) for z in (v, pv)]
    C = []
    for xx, yy in [(U[0], V[0]), (U[1], V[0]), (U[0], V[1]), (U[1], V[1])]:
        sx = xx.T @ b
        sy = a.T @ yy
        C.append(xx.T @ yy / count - sx * sy / (count * count))
    return tuple((q + q.T) / 2 for q in (C[0], C[1] + C[2], C[3])), float(np.min(count))


def _fit(a, b, ap, bp, min_count):
    proposed = _cov(a, b, ap, bp, min_count)
    if proposed is None:
        return None
    (c0, c1, c2), n = proposed

    def solve(r):
        G = c0 - r * c1 + r * r * c2
        gram = G[1:, 1:]
        if np.any(~np.isfinite(gram)):
            return None
        eig = np.linalg.eigvalsh(gram)
        scale = max(float(np.median(np.diag(gram))), 1.0e-12)
        # Pairwise moments may be indefinite due finite sampling. A bounded
        # stabilizer tends to zero with support; large corrections decline.
        lam = max(0.0, scale / n**0.5 - eig[0])
        if lam > 0.12 * scale or eig[-1] <= 0:
            return None
        penalized = gram + lam * np.eye(len(gram))
        if np.linalg.cond(penalized) > 1.0e5:
            return None
        coeff = np.linalg.solve(penalized, G[1:, 0])
        if abs(coeff[0]) >= 0.99:
            return None
        # Evaluate the unregularized cross-view innovation moment.
        q = G[0, 0] - 2 * coeff @ G[1:, 0] + coeff @ gram @ coeff
        if not np.isfinite(q) or q <= 1.0e-10:
            return None
        return q, coeff, lam

    def cost(r):
        fit = solve(float(r))
        return (
            1.0e100 if fit is None else float(n * np.log(fit[0]) + bool(r) * np.log(n))
        )

    grid = np.linspace(-0.90, 0.90, 9)
    k = int(np.argmin([cost(r) for r in grid]))
    candidates = [(cost(r), float(r)) for r in grid]
    if 0 < k < len(grid) - 1:
        opt = minimize_scalar(
            cost,
            bounds=(grid[k - 1], grid[k + 1]),
            method="bounded",
            options={"xatol": 0.025},
        )
        if opt.success:
            candidates.append((opt.fun, float(opt.x)))
    value, r = min(candidates, key=lambda x: x[0])
    if value >= 1.0e99:
        return None
    fit = solve(r)
    if fit is None:
        return None
    _, coeff, lam = fit
    return coeff, r, lam, int(n)


def _zscore(x, common=None):
    mean = np.nanmean(np.where(np.isfinite(x), x, np.nan), axis=0)
    scale = (
        np.nanstd(np.where(np.isfinite(x), x, np.nan), axis=0)
        if common is None
        else common
    )
    if np.any(~np.isfinite(scale)) or np.any(scale <= 1.0e-10):
        return None
    # Infinity is unavailable, not a numerical observation.
    return np.where(np.isfinite(x), (x - mean) / scale, np.nan)


def _replicas(x, za, zb, ticks, order):
    """Masked moment ranking plus leave-block-out sign and uncertainty guards."""
    n, d = x.shape
    q = za.shape[1]
    unavailable = (frozenset(), (), tuple(range(d)), ())
    if n < max(180, 8 * order * (d - 1 + q)):
        return unavailable
    if any(np.min(np.isfinite(v).sum(axis=0)) < 96 for v in (x, za, zb)):
        return unavailable
    xx = _zscore(x)
    with np.errstate(invalid="ignore"):
        scale = np.sqrt((np.nanvar(za, axis=0) + np.nanvar(zb, axis=0)) / 2)
    aa, bb = _zscore(za, scale), _zscore(zb, scale)
    if xx is None or aa is None or bb is None:
        return unavailable
    for j in range(q):
        ok = np.isfinite(aa[:, j]) & np.isfinite(bb[:, j])
        if ok.sum() < 96:
            return unavailable
        u = aa[ok, j]
        v = bb[ok, j]
        if abs(float(np.corrcoef(u, v)[0, 1])) > 0.999999:
            return unavailable
    h = _lag_views(xx, ticks, 1.0, order + 1)
    ha = _lag_views(aa, ticks, 1.0, order + 1)
    hb = _lag_views(bb, ticks, 1.0, order + 1)
    out = set()
    done = []
    undone = []
    receipts = []
    sections = np.array_split(np.arange(n), 5)
    rows = np.arange(n)
    # Strongest complete-design comparator uses every lag; likewise retain
    # all candidate visible/shared-source lags. State own lag is explicit.
    for j in range(d):
        cols = [(u, k) for k in range(1, order + 1) for u in range(d) if u != j]
        shared = [(u, k) for k in range(1, order + 1) for u in range(q)]

        def build(v, shift, target=j, observed_cols=cols, shared_cols=shared):
            return np.column_stack(
                [
                    h[shift][:, target],
                    h[shift + 1][:, target],
                    *[h[k + shift][:, u] for u, k in observed_cols],
                    *[v[k + shift][:, u] for u, k in shared_cols],
                ]
            )

        a, ap = build(ha, 0), build(ha, 1)
        b, bp = build(hb, 0), build(hb, 1)
        m = max(96, 3 * (a.shape[1] - 1))
        fit = _fit(a, b, ap, bp, m)
        if fit is None:
            undone.append(j)
            continue
        coef, r, lam, count = fit
        estimates = []
        for idx in sections:
            # Keep each removed chronological block and all lag overlap out
            # of its refit. Clock gaps are never compressed.
            keep = (rows < idx[0] - order - 2) | (rows > idx[-1] + order + 2)
            result = _fit(
                a[keep], b[keep], ap[keep], bp[keep], max(72, 2 * (a.shape[1] - 1))
            )
            if result is None:
                break
            estimates.append(result[0])
        if len(estimates) != len(sections):
            undone.append(j)
            continue
        samples = np.asarray(estimates)
        center = samples.mean(0)
        se = np.sqrt(
            (len(samples) - 1) / len(samples) * np.sum((samples - center) ** 2, axis=0)
        )
        coef_view = coef[1 : 1 + len(cols)]
        se_view = se[1 : 1 + len(cols)]
        signs = np.all(samples[:, 1 : 1 + len(cols)] * coef_view > 0, axis=0)
        significant = np.flatnonzero(
            signs & (np.abs(coef_view) >= 4 * np.maximum(se_view, 1.0e-10))
        )
        out.update((cols[i][0], j, cols[i][1]) for i in significant)
        done.append(j)
        receipts.append((j, count, float(r), float(lam), len(significant)))
    return frozenset(out), tuple(done), tuple(undone), tuple(receipts)


def unified_hypotheses(
    x,
    view_a=None,
    view_b=None,
    timestamps=None,
    view_a_timestamps=None,
    view_b_timestamps=None,
    *,
    sample_period=1.0,
    raw=None,
    channel=None,
    raw_timestamps=None,
    evidence_verified=False,
    declared_poles=None,
    recurrence_verified=False,
    replicate_scope_verified=False,
    state_scope_verified=False,
    noninformative_missingness=False,
    order=6,
):
    """All declarations are external trust boundaries, never authenticated.

    replicate_scope_verified means both sensors measure the same named relevant
    shared drivers in reconciled units with independent additive errors,
    no relevant omitted shared drivers, exogenous lagged structural inputs
    and stationary linear additive dynamics. state_scope_verified declares
    all unpaired counters actual physical observations, not unknown export
    filters; only accepted calibrated raw/inverse can represent paired states.
    noninformative_missingness declares the moment-specific masks don't change
    the target moments. Violating any can produce false ranks.
    """
    x = np.asarray(x, dtype=float)
    if raw is not None:
        kw = dict(
            timestamps=timestamps,
            raw_timestamps=raw_timestamps,
            sample_period=sample_period,
            evidence_verified=evidence_verified,
            declared_poles=declared_poles,
            recurrence_verified=recurrence_verified,
            order=order,
        )
        p = prepare_paired(x, raw, channel, **kw)
        baseline = hierarchical_hypotheses(x, raw, channel, **kw)
        base = baseline.edge_lags
        derived = p.derived_counts
        actual = p.values
        if p.state == "observed_only":
            return Unified(base, "unresolved_calibrated_state", derived_counts=derived)
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return Unified(frozenset(), "invalid_observed_scope")
        actual = x
        derived = ()

    def unresolved(reason):
        return Unified(base, reason, derived_counts=derived)

    if replicate_scope_verified is not True or state_scope_verified is not True:
        return unresolved("replicate_or_state_contract_missing")
    if x.ndim != 2 or len(x) < 180 or len(x) > 20000 or not 2 <= x.shape[1] <= 16:
        return unresolved("invalid_observed_scope")
    try:
        va, vb = (np.asarray(v, dtype=float) for v in (view_a, view_b))
        if va.ndim == 1:
            va = va[:, None]
        if vb.ndim == 1:
            vb = vb[:, None]
        if (
            va.ndim != 2
            or vb.ndim != 2
            or va.shape[1] != vb.shape[1]
            or not 1 <= va.shape[1] <= 2
            or not 1 <= len(va) <= 20000
            or not 1 <= len(vb) <= 20000
            or x.shape[1] + va.shape[1] > 16
        ):
            return unresolved("incompatible_replicate_shapes")
        times = (
            np.arange(len(x)) * sample_period
            if timestamps is None
            else np.asarray(timestamps, dtype=float)
        )
        ticks = _clock(times, len(x), sample_period, times[0])
        if view_a_timestamps is None:
            if len(va) != len(ticks):
                return unresolved("replicate_clock_missing")
            ta = ticks
        else:
            ta = _clock(view_a_timestamps, len(va), sample_period, times[0])
        if view_b_timestamps is None:
            if len(vb) != len(ticks):
                return unresolved("replicate_clock_missing")
            tb = ticks
        else:
            tb = _clock(view_b_timestamps, len(vb), sample_period, times[0])
        va = np.column_stack(
            [_aligned(va[:, j], ta, ticks) for j in range(va.shape[1])]
        )
        vb = np.column_stack(
            [_aligned(vb[:, j], tb, ticks) for j in range(vb.shape[1])]
        )
    except (ValueError, TypeError, IndexError):
        return unresolved("replicate_clock_or_shape_invalid")
    if (
        not all(np.isfinite(v).all() for v in (actual, va, vb))
        or not np.all(np.diff(ticks) == 1)
    ) and noninformative_missingness is not True:
        return unresolved("missingness_contract_not_established")
    g, done, undone, records = _replicas(actual, va, vb, ticks, order)
    # A failed local moment equation does not prove no edge. Preserve
    # its unadjusted observational baseline and explicitly flag unresolved.
    result = g | frozenset(e for e in base if e[1] not in done)
    return Unified(
        result,
        "conditional_replicated_moment_hypotheses_only"
        if done
        else "replicated_moments_unresolved",
        done,
        undone,
        derived,
        records,
    )
