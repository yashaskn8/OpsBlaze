"""Offline, conditional errors-in-variables lag comparison; never a causal proof.

Anchor to the strong mean-replicate graph. Correct only the externally
declared white independent replicate errors, not all observed covariances.
"""

from dataclasses import dataclass
import numpy as np

from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_paired import _aligned, _clock


@dataclass(frozen=True)
class Corrected:
    edge_lags: frozenset
    status: str
    anchor: frozenset
    changes: tuple = ()
    noise_variances: tuple = ()
    derived_counts: tuple = ()


def _mean_proxy(a, b):
    mask = np.stack([np.isfinite(a), np.isfinite(b)])
    count = mask.sum(0)
    return np.divide(
        np.where(mask[0], a, 0.0) + np.where(mask[1], b, 0.0),
        count,
        out=np.full_like(a, np.nan),
        where=count > 0,
    )


def _noise(a, b):
    """Separate sensor variances from same-tick cross-replicate covariance.

    Independent additive zero-mean errors and common units are external
    requirements. Negative or materially incompatible block estimates are
    evidence of an unqualified calibration, not a license to clip them.
    """
    result = []
    for j in range(a.shape[1]):
        estimates = []
        for rows in [np.arange(len(a)), *np.array_split(np.arange(len(a)), 3)]:
            ok = np.isfinite(a[rows, j]) & np.isfinite(b[rows, j])
            if ok.sum() < 64:
                return None
            x = a[rows, j][ok]
            y = b[rows, j][ok]
            x = x - x.mean()
            y = y - y.mean()
            c = np.mean(x * y)
            va = np.mean(x * x) - c
            vb = np.mean(y * y) - c
            if min(c, va, vb) <= 1.0e-9:
                return None
            estimates.append((float(va), float(vb)))
        main = np.asarray(estimates[0])
        blocks = np.asarray(estimates[1:])
        if np.any(blocks < main / 3) or np.any(blocks > main * 3):
            return None
        result.append(tuple(main))
    return tuple(result)


def _weighted(a, b, noise):
    out = np.full_like(a, np.nan)
    var = np.full_like(a, np.nan)
    for j, (va, vb) in enumerate(noise):
        oa = np.isfinite(a[:, j])
        ob = np.isfinite(b[:, j])
        both = oa & ob
        # For independent same-unit measurements, inverse-variance weights
        # minimize the unbiased fused measurement variance.
        w = vb / (va + vb)
        out[both, j] = w * a[both, j] + (1 - w) * b[both, j]
        var[both, j] = va * vb / (va + vb)
        out[oa & ~ob, j] = a[oa & ~ob, j]
        var[oa & ~ob, j] = va
        out[ob & ~oa, j] = b[ob & ~oa, j]
        var[ob & ~oa, j] = vb
    return out, var


def _indices(ticks, order):
    result = [np.arange(len(ticks))]
    for k in range(1, order + 1):
        wanted = ticks - k
        pos = np.searchsorted(ticks, wanted)
        valid = (pos < len(ticks)) & (pos < np.arange(len(ticks)))
        good = np.flatnonzero(valid)
        good = good[ticks[pos[good]] == wanted[good]]
        r = np.full(len(ticks), -1, dtype=int)
        r[good] = pos[good]
        result.append(r)
    return result


def _noise_gram(indices, var, rows, rho, order, *, centered):
    """Expected nuisance-error Gram for lagged, AR-filtered white errors.

    Include same-sample off-diagonal covariances between adjacent lags.
    When centered, remove the exact expected mean product, since the same
    clock-index sensor error can occur in multiple overlapping rows.
    """
    q = var.shape[1]
    m = len(rows)
    out = np.zeros((q * order, q * order))
    for j in range(q):
        current = [indices[k][rows] for k in range(1, order + 1)]
        prior = [indices[k + 1][rows] for k in range(1, order + 1)]
        if any(np.any(p < 0) for p in current + prior):
            return None
        v = var[:, j]
        if any(np.any(~np.isfinite(v[p])) for p in current + prior):
            return None
        sums = np.zeros((order, len(v)))
        block = np.zeros((order, order))
        for i in range(order):
            cur_idx, prev_idx = current[i], prior[i]
            block[i, i] = float(np.sum(v[cur_idx] + rho * rho * v[prev_idx]))
            if i + 1 < order:
                # l at lag k+1 is the adjacent next regressor's current
                # time. The cross covariance is exactly -rho * variance.
                block[i, i + 1] = block[i + 1, i] = -rho * float(np.sum(v[prev_idx]))
            if centered:
                sums[i] = np.bincount(cur_idx, minlength=len(v)) - rho * np.bincount(
                    prev_idx, minlength=len(v)
                )
        if centered:
            safe = np.where(np.isfinite(v), v, 0.0)
            block -= (sums * safe) @ sums.T / m
        base = j * order
        out[base : base + order, base : base + order] = block
    return out


def _fit(a, b, rows, test, index, var, order, visible_cols):
    n = len(rows)
    m = len(test)
    x, y = a[rows], b[rows]
    # Physical own memory and AR innovations compete inside each support.
    mu, mv = x.mean(0), y.mean(0)
    ax = x - mu
    bx = y - mv

    def solve(r):
        block = _noise_gram(index, var, rows, r, order, centered=True)
        if block is None:
            return None
        Z = ax - r * bx
        G = Z[:, 1:].T @ Z[:, 1:]
        rhs = Z[:, 1:].T @ Z[:, 0]
        corrected = G.copy()
        corrected[visible_cols:, visible_cols:] -= block
        eig = np.linalg.eigvalsh(corrected)
        scale = max(float(np.median(np.diag(G))), 1.0e-12)
        ridge = max(0.0, scale * 1.0e-4 - eig[0])
        if ridge > 0.05 * scale or eig[-1] <= 0:
            return None
        beta = np.linalg.solve(corrected + ridge * np.eye(len(corrected)), rhs)
        if abs(beta[0]) >= 0.99:
            return None
        e = Z[:, 0] - Z[:, 1:] @ beta
        nuisance = beta[visible_cols:]
        rss = float(e @ e - nuisance @ block @ nuisance)
        if not np.isfinite(rss) or rss <= 0:
            return None
        return n * np.log(rss / n) + bool(r) * np.log(n), beta, ridge

    # Prespecified bounded profiling grid; compare full model under the same
    # family. No label-based choice or retuned significance threshold.
    options = []
    for r in (-0.9, -0.7, -0.5, -0.3, -0.1, 0.0, 0.1, 0.3, 0.5, 0.7, 0.9):
        fit = solve(r)
        if fit:
            options.append((fit[0], r, fit[1], fit[2]))
    if not options:
        return None
    _, r, beta, ridge = min(options)
    e = (a[test] - mu) - r * (b[test] - mv)
    diff = e[:, 0] - e[:, 1:] @ beta
    # The held-out coefficient and intercept are treated as fixed; purged
    # time blocks avoid overlap of train/evaluation replicate errors.
    block = _noise_gram(index, var, test, r, order, centered=False)
    if block is None:
        return None
    nuisance = beta[visible_cols:]
    loss = float(diff @ diff - nuisance @ block @ nuisance)
    if loss <= 0 or not np.isfinite(loss):
        return None
    return m * np.log(loss / m), float(r), float(ridge)


def _contest(actual, fused, var, ticks, target, graphs, order):
    n = len(actual)
    d = actual.shape[1]
    q = fused.shape[1]
    rows = np.arange(n)
    h = _lag_views(actual, ticks, 1.0, order + 2)
    hz = _lag_views(fused, ticks, 1.0, order + 1)
    iv = _indices(ticks, order + 1)
    cols = sorted({(u, k) for g in graphs for u, v, k in g if v == target})
    all_mask = np.isfinite(np.column_stack([h[k][:, target] for k in range(3)])).all(
        axis=1
    )
    for u, k in cols:
        all_mask &= np.isfinite(h[k][:, u]) & np.isfinite(h[k + 1][:, u])
    for k in range(1, order + 2):
        all_mask &= np.isfinite(hz[k]).all(axis=1)
    n_ok = int(all_mask.sum())
    if n_ok < max(120, 8 * (len(cols) + q * order + 2)):
        return graphs[0], ()
    nuisance = [(j, k) for j in range(q) for k in range(1, order + 1)]
    sections = np.array_split(rows, 3)
    scores = {}
    for g in graphs:
        pp = sorted((u, k) for u, _, k in g)
        a = np.column_stack(
            [
                h[0][:, target],
                h[1][:, target],
                *[h[k][:, u] for u, k in pp],
                *[hz[k][:, j] for j, k in nuisance],
            ]
        )
        b = np.column_stack(
            [
                h[1][:, target],
                h[2][:, target],
                *[h[k + 1][:, u] for u, k in pp],
                *[hz[k + 1][:, j] for j, k in nuisance],
            ]
        )
        costs = []
        for section in sections:
            test = rows[all_mask & (rows >= section[0]) & (rows <= section[-1])]
            train = rows[
                all_mask
                & ((rows < section[0] - order - 2) | (rows > section[-1] + order + 2))
            ]
            if len(test) < 32 or len(train) < max(80, 5 * (len(pp) + q * order + 1)):
                return graphs[0], ()
            opt = _fit(a, b, train, test, iv, var, order, 1 + len(pp))
            if opt is None:
                return graphs[0], ()
            costs.append(
                opt[0]
                + len(pp) * (np.log(n_ok) + 2 * np.log(max(2, (d - 1) * order))) / 3
            )
        scores[g] = np.asarray(costs)
    base = graphs[0]
    winners = [
        g
        for g in graphs[1:]
        if np.all(scores[g] < scores[base])
        and float(sum(scores[base] - scores[g])) > np.log(len(graphs))
    ]
    if not winners:
        return base, ()
    best = min(winners, key=lambda g: float(sum(scores[g])))
    return best, (target, n_ok, tuple(map(float, scores[base] - scores[best])))


def corrected_hypotheses(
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
    white_errors_verified=False,
    order=6,
):
    """Conditional fit only: same nuisance driver, white independent errors,
    exogenous structural innovations and noninformative masks must be external.

    Correction uses only sensor variance derived from paired telemetry; the
    incumbent mean-proxy graph is retained when a comparison is unavailable.
    """
    x = np.asarray(x, dtype=float)
    derived = ()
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
        prev = hierarchical_hypotheses(x, raw, channel, **kw)
        base = prev.edge_lags
        actual = p.values
        derived = p.derived_counts
        if p.state == "observed_only":
            return Corrected(
                base, "unresolved_calibrated_state", base, derived_counts=derived
            )
    else:
        try:
            base = matched_hypotheses(
                x, order, timestamps=timestamps, sample_period=sample_period
            ).edge_lags
        except ValueError:
            return Corrected(frozenset(), "invalid_observed_scope", frozenset())
        actual = x

    def fallback(reason):
        return Corrected(base, reason, base, derived_counts=derived)

    if replicate_scope_verified is not True or state_scope_verified is not True:
        return fallback("replicate_or_state_contract_missing")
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
            or actual.shape[1] + va.shape[1] > 16
        ):
            return fallback("incompatible_replicate_shapes")
        times = (
            np.arange(len(x)) * sample_period
            if timestamps is None
            else np.asarray(timestamps, dtype=float)
        )
        ticks = _clock(times, len(x), sample_period, times[0])

        def clock(t, m):
            if t is None:
                if m != len(ticks):
                    raise ValueError("missing replicate clock")
                return ticks
            return _clock(t, m, sample_period, times[0])

        ta = clock(view_a_timestamps, len(va))
        tb = clock(view_b_timestamps, len(vb))
        va = np.column_stack(
            [_aligned(va[:, j], ta, ticks) for j in range(va.shape[1])]
        )
        vb = np.column_stack(
            [_aligned(vb[:, j], tb, ticks) for j in range(vb.shape[1])]
        )
    except (ValueError, TypeError, IndexError):
        return fallback("replicate_clock_or_shape_invalid")
    if (
        not all(np.isfinite(v).all() for v in (actual, va, vb))
        or not np.all(np.diff(ticks) == 1)
    ) and noninformative_missingness is not True:
        return fallback("missingness_contract_not_established")
    dim = actual.shape[1]
    mean = _mean_proxy(va, vb)
    mean_series = np.column_stack([actual, mean])
    hm = _lag_views(mean_series, ticks, 1.0, order + 2)
    anchor = frozenset(
        e for e in _clock_innovations(hm, order) if max(e[0], e[1]) < dim
    )
    if white_errors_verified is not True:
        return Corrected(
            base,
            "white_replicate_error_contract_missing",
            anchor,
            derived_counts=derived,
        )
    noise = _noise(va, vb)
    if noise is None:
        return Corrected(
            anchor, "replicate_variance_unresolved", anchor, derived_counts=derived
        )
    fused, var = _weighted(va, vb, noise)
    hw = _lag_views(np.column_stack([actual, fused]), ticks, 1.0, order + 2)
    alt = frozenset(e for e in _clock_innovations(hw, order) if max(e[0], e[1]) < dim)
    out = set(anchor)
    notes = []
    for v in range(dim):
        incumbent = frozenset(e for e in anchor if e[1] == v)
        weighted = frozenset(e for e in alt if e[1] == v)
        dense = _dense(hm, order, v)
        options = [incumbent, weighted]
        if dense:
            g, channels, _ = dense
            visible = frozenset(e for e in g if e[0] < dim) | frozenset(
                e for e in incumbent if e[0] not in channels
            )
            options += [visible, incumbent | visible, incumbent & visible]
        options = list(dict.fromkeys(options))
        if len(options) < 2:
            continue
        chosen, receipt = _contest(actual, fused, var, ticks, v, options, order)
        if receipt:
            out.difference_update(incumbent)
            out.update(chosen)
            notes.append(receipt)
    return Corrected(
        frozenset(out),
        "conditional_eiv_hypotheses_only",
        anchor,
        tuple(notes),
        tuple(tuple(map(float, r)) for r in noise),
        derived,
    )
