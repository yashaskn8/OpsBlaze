"""Genesis XVI unified multi-lag temporal causal discovery & normal-history latent factor inference.

Pure NumPy + standard library (zero external ML dependencies, strictly read-only, label-free):
1. `discover_multilag_edges`: Adaptive-order sparse VAR(p) with Bayesian lag-order selection
   (`lag = 1..max_lag`), two-half sign stability, contemporaneous-conditioned & parent-conditioned
   PCMCI-style testing, nonlinear Spearman/hinge delayed checks, bidirectional feedback-pair
   detection, NaN-masked missing-observation handling, and irregular-timestamp gap binning.
2. `discover_normal_latent_factors`: Joint sparse-plus-low-rank / EM Factor Analysis (`k = 0..K`)
   over correlation-graph cliques (`m >= 3`) combined with Marchenko-Pastur eigenvalue excess,
   spectral gap (`lam_1 / lam_2`), vanishing-tetrad consistency (`m >= 4`), and exact DAG-vs-factor
   ambiguity reporting (`bidirected_edges`, `latent_factor_groups`, `confounder_status`).

Never forces a unique directed edge when the data equally supports a latent common driver;
explicitly distinguishes `EQUIV_CLIQUE_OR_LATENT` (3-node symmetric clique) from
`LIKELY_LATENT_FACTOR` (4+ node factor passing vanishing tetrads & BIC) and `NONE`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations
from fractions import Fraction
from typing import Any

import numpy as np

from backend.investigator.rank_statistics import average_ranks_1d


@dataclass(frozen=True)
class MultiLagResult:
    selected_lag_order: int
    lag_bic_curve: tuple[tuple[int, float], ...]
    lagged_edges: tuple[tuple[int, int], ...]
    edge_lags: dict[tuple[int, int], tuple[int, ...]]
    feedback_pairs: tuple[tuple[int, int], ...]
    nonlinear_lagged_edges: tuple[tuple[int, int], ...]
    whitened_residuals: np.ndarray
    auto_max: float
    used_irregular_binning: bool = False
    missing_rows_masked: int = 0

    def to_summary(self) -> dict[str, Any]:
        return {
            "selected_lag_order": self.selected_lag_order,
            "lag_bic_curve": [{"lag": k, "bic": round(v, 2)} for k, v in self.lag_bic_curve],
            "lagged_edges": [list(e) for e in self.lagged_edges],
            "edge_lags": {f"{u}->{v}": list(ls) for (u, v), ls in sorted(self.edge_lags.items())},
            "feedback_pairs": [list(e) for e in self.feedback_pairs],
            "nonlinear_lagged_edges": [list(e) for e in self.nonlinear_lagged_edges],
            "auto_max": round(self.auto_max, 4),
            "used_irregular_binning": self.used_irregular_binning,
            "missing_rows_masked": self.missing_rows_masked,
        }


@dataclass(frozen=True)
class LatentFactorGroup:
    nodes: tuple[int, ...]
    n_factors: int
    eigen_top: float
    eigen_second: float
    eigen_ratio: float
    factor_loadings: tuple[float, ...]
    rmsea_like: float
    tetrad_max_abs: float | None
    confounder_status: str  # "LIKELY_LATENT_FACTOR" | "EQUIV_CLIQUE_OR_LATENT"
    bic_delta_vs_indep: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": list(self.nodes),
            "n_factors": self.n_factors,
            "eigen_top": round(self.eigen_top, 4),
            "eigen_second": round(self.eigen_second, 4),
            "eigen_ratio": round(self.eigen_ratio, 4),
            "factor_loadings": [round(x, 4) for x in self.factor_loadings],
            "rmsea_like": round(self.rmsea_like, 4),
            "tetrad_max_abs": round(self.tetrad_max_abs, 4) if self.tetrad_max_abs is not None else None,
            "confounder_status": self.confounder_status,
            "bic_delta_vs_indep": round(self.bic_delta_vs_indep, 2),
        }


@dataclass(frozen=True)
class NormalLatentResult:
    latent_factor_groups: tuple[LatentFactorGroup, ...]
    bidirected_edges: tuple[tuple[int, int], ...]
    normal_confounded_pairs: tuple[tuple[int, int, float], ...]
    normal_latent_eigen_excess: float
    global_n_factors_bic: int

    def to_summary(self) -> dict[str, Any]:
        return {
            "latent_factor_groups": [g.to_dict() for g in self.latent_factor_groups],
            "bidirected_edges": [list(e) for e in self.bidirected_edges],
            "normal_confounded_pairs": [{"a": a, "b": b, "resid_corr": round(r, 4)} for a, b, r in self.normal_confounded_pairs],
            "normal_latent_eigen_excess": round(self.normal_latent_eigen_excess, 4),
            "global_n_factors_bic": self.global_n_factors_bic,
        }


def _robust_standardize_masked(data: np.ndarray) -> tuple[np.ndarray, int]:
    """Robustly standardize columns while masking NaN/Inf cleanly (zero imputation bias)."""
    arr = np.asarray(data, dtype=np.float64)
    finite_rows = np.all(np.isfinite(arr), axis=1)
    n_masked = int(arr.shape[0] - np.sum(finite_rows))
    out = arr.copy()
    for j in range(arr.shape[1]):
        col = arr[:, j]
        ok = np.isfinite(col)
        if not np.any(ok):
            out[:, j] = np.nan
            continue
        vals = col[ok]
        floor = 1e-6
        amplitude = float(np.max(np.abs(vals)))
        # Even finite telemetry can overflow the median's averaging or the
        # squared-deviation accumulation. Keep the ordinary arithmetic path
        # bit-for-bit; only rescale amplitudes outside a conservative safe
        # sum-of-squares range, and transform the existing units-aware floor
        # by the same factor.
        safe_amplitude = math.sqrt(np.finfo(np.float64).max / (16.0 * len(vals)))
        if amplitude > safe_amplitude:
            vals = vals / amplitude
            floor /= amplitude
        med = float(np.median(vals))
        mad = float(np.median(np.abs(vals - med))) * 1.4826
        sd = float(np.std(vals))
        scale = max(min(sd, 1.4 * mad) if mad > floor else sd, floor)
        out[ok, j] = np.clip((vals - med) / scale, -4.5, 4.5)
        out[~ok, j] = np.nan
    return out, n_masked


def _exact_finite_mean(values: np.ndarray) -> float:
    """Mean of finite IEEE-754 observations after a raw sum overflows.

    Only used for overflowed bin/channel pairs. Every finite binary64 is an
    integer multiple of 2**-1074; exact integer accumulation avoids both
    overflow and cancellation before the final correctly rounded mean.
    """
    total = 0
    for value in values:
        numerator, denominator = float(value).as_integer_ratio()
        total += numerator << (1074 - (denominator.bit_length() - 1))
    return float(Fraction(total, len(values) << 1074))


def _bin_irregular_series(
    data: np.ndarray, timestamps: np.ndarray, *, max_lag: int = 6,
) -> np.ndarray:
    """Median-step bins, with bounded gaps isolated beyond the lag horizon.

    If the full grid exceeds the existing allocation budget, shorten only
    gaps whose rounded distance exceeds max_lag. Every distinct occupied
    bin retains a distinct position, and all pairwise distances at or below
    max_lag are unchanged. Return no temporal rows if a safe bounded grid
    is impossible; never collapse distant measurements into the last bin.
    """
    ts = np.asarray(timestamps, dtype=np.float64)
    if len(ts) < 4 or not np.all(np.isfinite(ts)):
        return data
    order = np.argsort(ts, kind="mergesort")
    ts = ts[order]
    arr = data[order]
    with np.errstate(over="ignore", invalid="ignore"):
        diffs = np.diff(ts)
    if not np.isfinite(diffs).all():
        return arr[:0].copy()
    pos_diffs = diffs[diffs > 1e-9]
    if len(pos_diffs) == 0:
        return arr[:0].copy()
    step = float(np.median(pos_diffs))
    if not math.isfinite(step) or step <= 0.0:
        return arr[:0].copy()
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        positions = np.rint((ts - ts[0]) / step)
    # Above the exact-integer range, float tick coordinates no longer
    # distinguish neighboring slots reliably.
    if not np.isfinite(positions).all() or positions[-1] > 2**53 - 1:
        return arr[:0].copy()
    idx = positions.astype(np.int64)
    budget = max(arr.shape[0] * 3, 64)
    n_bins = max(int(idx[-1]) + 1, 8)
    if n_bins > budget:
        # A shortened gap is still greater than every admissible lag.
        # Any pair spanning such a gap was, and remains, outside the lag
        # horizon. Pairs within the horizon cross only unchanged gaps.
        separator = min(max(1, int(max_lag)) + 1, budget + 1)
        bounded_diffs = np.minimum(np.diff(idx), separator)
        idx = np.r_[0, np.cumsum(bounded_diffs, dtype=np.int64)]
        n_bins = max(int(idx[-1]) + 1, 8)
        if n_bins > budget:
            return arr[:0].copy()
    bins = np.full((n_bins, arr.shape[1]), np.nan, dtype=np.float64)
    counts = np.zeros((n_bins, arr.shape[1]), dtype=np.float64)
    sums = np.zeros((n_bins, arr.shape[1]), dtype=np.float64)
    with np.errstate(over="ignore", invalid="ignore"):
        for r_i, b_i in enumerate(idx):
            row = arr[r_i]
            ok = np.isfinite(row)
            sums[b_i, ok] += row[ok]
            counts[b_i, ok] += 1.0
    has = counts > 0.0
    ordinary = has & np.isfinite(sums)
    bins[ordinary] = sums[ordinary] / counts[ordinary]
    # Preserve ordinary arithmetic exactly. Recompute only the finite
    # observations whose raw sum exceeded range (the finite mean need not).
    for b_i, col in np.argwhere(has & ~np.isfinite(sums)):
        lo = np.searchsorted(idx, b_i, side="left")
        hi = np.searchsorted(idx, b_i, side="right")
        vals = arr[lo:hi, col]
        bins[b_i, col] = _exact_finite_mean(vals[np.isfinite(vals)])
    return bins


def _spearman_1d(a: np.ndarray, b: np.ndarray) -> float:
    """Pairwise rank association, assigning equal measured values equal ranks."""
    a, b = np.asarray(a), np.asarray(b)
    if a.ndim != 1 or b.shape != a.shape or len(a) < 12:
        return 0.0
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        return 0.0
    ra, rb = average_ranks_1d(a), average_ranks_1d(b)
    ra -= ra.mean()
    rb -= rb.mean()
    dn = float(np.linalg.norm(ra) * np.linalg.norm(rb))
    return float(np.dot(ra, rb) / dn) if dn > 1e-12 else 0.0


def _lag_regression_t(
    zw: np.ndarray,
    u: int,
    v: int,
    lag: int,
    *,
    cond_lag_cols: tuple[tuple[int, int], ...] = (),
    include_contemp: bool = True,
    include_prev_u: bool = False,
    nl_transform: str | None = None,
) -> tuple[float, float, int]:
    """OLS t-statistic of `u_{t-lag} -> v_t` with NaN masking & optional conditioning parents."""
    n = zw.shape[0]
    if n <= lag + 12:
        return 0.0, 0.0, 0
    y = zw[lag:, v]
    src = zw[: n - lag, u]
    if nl_transform == "abs":
        src = np.abs(src)
    elif nl_transform == "sq":
        src = np.clip(src * src - 1.0, -4.0, 8.0)
    cols = [np.ones(n - lag, dtype=np.float64), src]
    # Own autocorrelation at lag 1 and at `lag` (blocks own AR(p) echo!).
    cols.append(zw[lag - 1 : n - 1, v])
    if lag > 1:
        cols.append(zw[: n - lag, v])
    if include_contemp and nl_transform is None:
        uc = zw[lag:, u]
        cols.append(uc)
        # Also condition on monotonic saturating basis of u_t when testing lag == 1 so
        # contemporaneous nonlinear edges (tanh/arctan/cbrt) cannot leak into reverse lag-1!
        if lag == 1:
            cols.append(2.0 * uc / (1.0 + np.abs(uc)))
            cols.append(np.maximum(uc, 0.0))
    if include_prev_u and lag >= 2 and nl_transform is None:
        # Conditioning on u_{t-1} kills AR(1)-induced lag-2..6 echoes from contemporaneous u_t -> v_t!
        cols.append(zw[lag - 1 : n - 1, u])
    for pc_node, pc_lag in cond_lag_cols:
        if pc_lag <= lag and (pc_node != u or pc_lag != lag):
            cols.append(zw[lag - pc_lag : n - pc_lag, pc_node])
    X = np.column_stack(cols)
    ok = np.isfinite(y) & np.all(np.isfinite(X), axis=1)
    n_ok = int(np.sum(ok))
    p = X.shape[1]
    if n_ok < max(p + 10, 24):
        return 0.0, 0.0, n_ok
    Xo = X[ok]
    yo = y[ok]
    reg = np.eye(p, dtype=np.float64) * 0.25
    reg[0, 0] = 0.0
    G = Xo.T @ Xo + reg
    try:
        beta = np.linalg.solve(G, Xo.T @ yo)
        ev = yo - Xo @ beta
        se2 = float(np.dot(ev, ev)) / max(n_ok - p, 1)
        # Solve e_1 column directly instead of full inverse (faster!).
        e1 = np.zeros(p, dtype=np.float64)
        e1[1] = 1.0
        g11 = float(np.linalg.solve(G, e1)[1])
        t_stat = abs(float(beta[1])) / math.sqrt(max(se2 * g11, 1e-12))
        return float(beta[1]), t_stat, n_ok
    except np.linalg.LinAlgError:
        return 0.0, 0.0, n_ok


def discover_multilag_edges(
    fit: np.ndarray,
    *,
    max_lag: int = 6,
    timestamps: np.ndarray | None = None,
    t_crit: float = 4.0,
    min_coef: float = 0.20,
    check_nonlinear: bool = True,
) -> MultiLagResult:
    """Adaptive-order sparse VAR(p) + PCMCI-style conditioned multi-lag causal discovery.

    Zero incident labels used. Handles:
    - Pure lag-1, lag-2, lag-3, lag-5, and mixed-lag mechanisms via BIC order selection.
    - Variable/irregular sampling when `timestamps` is provided.
    - Missing observations via exact row-level NaN masking (never imputing false zeros).
    - Indirect chain suppression (`u_{t-2} -> m_{t-1} -> v_t`) via parent-conditioned re-test.
    - Bidirectional feedback pairs (`u_{t-l1} -> v_t` and `v_{t-l2} -> u_t`).
    - Nonlinear delayed links (quadratic/magnitude effects) via residual Spearman & basis tests.
    """
    arr = np.asarray(fit, dtype=np.float64)
    used_bin = False
    if timestamps is not None:
        ts = np.asarray(timestamps, dtype=np.float64)
        original_rows = arr.shape[0]
        if ts.shape != (original_rows,) or not np.isfinite(ts).all():
            return MultiLagResult(0, ((0, 0.0),), (), {}, (), (), arr[:0].copy(),
                                  0.0, True, original_rows)
        if len(ts) >= 8:
            with np.errstate(over="ignore", invalid="ignore"):
                chronological = np.diff(ts)
                diffs = np.diff(np.sort(ts))
                irregular = (
                    not np.isfinite(diffs).all()
                    or np.any(chronological <= 0.0)
                    or float(np.std(diffs)) > 0.15 * max(float(np.median(diffs)), 1e-9)
                )
            if irregular:
                arr = _bin_irregular_series(arr, ts, max_lag=max_lag)
                used_bin = True
                if len(arr) == 0:
                    return MultiLagResult(0, ((0, 0.0),), (), {}, (), (), arr,
                                          0.0, used_bin, original_rows)

    zw, n_masked = _robust_standardize_masked(arr)
    n, d = zw.shape
    eff_max_lag = min(max_lag, max(1, (n - 24) // max(d + 2, 4)))
    if n < 40 or d < 2 or eff_max_lag < 1:
        return MultiLagResult(0, ((0, 0.0),), (), {}, (), (), zw[:0].copy(), 0.0, used_bin, n_masked)

    # Step 1: Compute max own-lag autocorrelation strictly from AR(1) diagonal first.
    auto_max = 0.0
    has_nans = n_masked > 0
    if not has_nans:
        A0, B0 = zw[:-1], zw[1:]
        A0c, B0c = A0 - A0.mean(axis=0), B0 - B0.mean(axis=0)
        A0n = np.maximum(np.linalg.norm(A0c, axis=0), 1e-9)
        B0n = np.maximum(np.linalg.norm(B0c, axis=0), 1e-9)
        diag_r = np.sum(A0c * B0c, axis=0) / (A0n * B0n)
        auto_max = float(np.max(np.abs(diag_r)))
    else:
        for j in range(d):
            a, b = zw[:-1, j], zw[1:, j]
            ok = np.isfinite(a) & np.isfinite(b)
            if int(np.sum(ok)) >= 16:
                r = np.corrcoef(a[ok], b[ok])[0, 1]
                if math.isfinite(r):
                    auto_max = max(auto_max, abs(float(r)))

    # Step 2: Fast BLAS marginal lagged screen across lags 1..scan_lag!
    # Early-return in <0.5ms on purely i.i.d. graphs (zero wasted VAR(0..6) solves!).
    scan_lag = min(max_lag, eff_max_lag)
    if d > 16:
        scan_lag = min(scan_lag, 3)

    lag_corr_mats: dict[int, np.ndarray] = {}
    max_screen_r = 0.0
    if not has_nans:
        for lag in range(1, scan_lag + 1):
            A_lag = zw[: n - lag]
            B_lag = zw[lag:]
            Ac = A_lag - A_lag.mean(axis=0)
            Bc = B_lag - B_lag.mean(axis=0)
            An = np.maximum(np.linalg.norm(Ac, axis=0), 1e-9)
            Bn = np.maximum(np.linalg.norm(Bc, axis=0), 1e-9)
            R_lag = (Ac.T @ Bc) / (An[:, None] * Bn[None, :])
            lag_corr_mats[lag] = R_lag
            R_off = R_lag.copy()
            np.fill_diagonal(R_off, 0.0)
            lm = float(np.max(np.abs(R_off)))
            if lm > max_screen_r:
                max_screen_r = lm
        if auto_max < 0.20 and max_screen_r < 0.22 and not check_nonlinear:
            return MultiLagResult(0, ((0, 0.0),), (), {}, (), (), zw[:0].copy(), auto_max, used_bin, n_masked)

    # Step 3: Adaptive Bayesian Lag-Order Selection over regularized VAR(p), p=0..eff_max_lag.
    # Evaluate all lags on identical target slice [eff_max_lag : n] so BICs are strictly comparable!
    t_start = eff_max_lag
    valid_t = np.all(np.isfinite(zw[t_start:]), axis=1)
    for k in range(1, eff_max_lag + 1):
        valid_t &= np.all(np.isfinite(zw[t_start - k : n - k]), axis=1)
    n_cmp = int(np.sum(valid_t))
    bic_curve: list[tuple[int, float]] = []
    best_p = 0
    best_bic = math.inf
    # Lag-order screening can suggest a search horizon without fitting a
    # joint positive-order VAR. That is not a whitening receipt.
    fitted_order = 0
    best_resid = zw[:0].copy()

    if auto_max >= 0.20 or max_screen_r >= 0.22 or has_nans:
        if n_cmp >= max(d * (eff_max_lag + 1) + 12, 32):
            Y_cmp = zw[t_start:][valid_t]
            for p_ord in range(0, eff_max_lag + 1):
                if p_ord == 0:
                    E = Y_cmp - np.mean(Y_cmp, axis=0)
                    k_par = d
                else:
                    lags_list = [zw[t_start - k : n - k][valid_t] for k in range(1, p_ord + 1)]
                    X_cmp = np.column_stack([np.ones(n_cmp, dtype=np.float64), *lags_list])
                    p_dim = X_cmp.shape[1]
                    reg = np.eye(p_dim, dtype=np.float64) * 1.5
                    reg[0, 0] = 0.0
                    B = np.linalg.solve(X_cmp.T @ X_cmp + reg, X_cmp.T @ Y_cmp)
                    E = Y_cmp - X_cmp @ B
                    k_par = d * p_dim
                rss_sum = float(np.sum(np.log(np.maximum(np.mean(E * E, axis=0), 1e-10))))
                bic = n_cmp * rss_sum + k_par * math.log(n_cmp)
                bic_curve.append((p_ord, bic))
                if bic < best_bic:
                    best_bic = bic
                    best_p = p_ord
                    fitted_order = p_ord
                    best_resid = E if fitted_order >= 1 else zw[:0].copy()
        else:
            best_p = min(eff_max_lag, 3)
            bic_curve.append((0, 0.0))
    else:
        bic_curve.append((0, 0.0))

    raw_cands: dict[tuple[int, int, int], tuple[float, float]] = {}  # (u, v, lag) -> (coef, t_stat)
    for lag in range(1, scan_lag + 1):
        R_lag = lag_corr_mats.get(lag)
        if R_lag is not None:
            R_off = R_lag.copy()
            np.fill_diagonal(R_off, 0.0)
            if float(np.max(np.abs(R_off))) < 0.18:
                continue
        for u in range(d):
            for v in range(d):
                if u == v:
                    continue
                if R_lag is not None and abs(float(R_lag[u, v])) < 0.18:
                    continue
                coef, t_st, n_ok = _lag_regression_t(
                    zw, u, v, lag, include_contemp=True, include_prev_u=(lag >= 2),
                )
                # Slight Bonferroni adjustment over scanned lags to control false positives!
                lag_thr = t_crit + 0.20 * max(0, lag - 1)
                if n_ok >= 24 and t_st >= lag_thr and abs(coef) >= min_coef:
                    raw_cands[(u, v, lag)] = (coef, t_st)

    # Step 4: PCMCI-style parent-conditioned pruning!
    # Condition on:
    # (a) strictly shorter-lag mediators (`m_lag < lag` with `u -> m` present), AND
    # (b) stronger same-lag parents (`m_lag == lag` with `t_m > t_u`) that actually correlate
    #     with `u` (`|R_0[u, m]| >= 0.20`), killing indirect echoes like `0_{t-1} -- 1_{t-1} -> 7_t`
    #     without letting unrelated parents prune true links!
    R_0: np.ndarray | None = None
    if not has_nans and d >= 2:
        R_0 = np.nan_to_num(np.corrcoef(zw, rowvar=False), nan=0.0)
        np.fill_diagonal(R_0, 1.0)
    by_target: dict[int, list[tuple[float, int, int, float]]] = {}
    for (u, v, lag), (coef, t_st) in raw_cands.items():
        by_target.setdefault(v, []).append((t_st, u, lag, coef))

    # Precompute innovation correlation matrix (from VAR(p) residual) to distinguish true
    # cross-lag feedback loops (orthogonal innovations) from AR(1) bleed of contemporaneous edges.
    R_innov: np.ndarray | None = None
    if fitted_order >= 1 and best_resid.shape[0] >= 24:
        with np.errstate(divide="ignore", invalid="ignore"):
            R_innov = np.corrcoef(best_resid, rowvar=False)
        np.fill_diagonal(R_innov, 1.0)

    confirmed_lags: dict[tuple[int, int], list[int]] = {}
    confirmed_best_t: dict[tuple[int, int], float] = {}
    half = n // 2
    for v, items in by_target.items():
        items.sort(reverse=True)
        v_parent_lags = {(ou, ol) for _, ou, ol, _ in items}
        for t_st, u, lag, _coef in items:
            mediators = [
                (m_node, m_lag)
                for (m_node, m_lag) in v_parent_lags
                if m_node != u and m_lag < lag and (u, m_node, lag - m_lag) in raw_cands
            ]
            # Same-lag stronger parents correlated with u (blocks indirect contemporaneous parents at t-lag).
            same_lag_conf = [
                (ou, ol)
                for ot, ou, ol, _ in items
                if ou != u and ol == lag and ot > t_st and (R_0 is None or abs(float(R_0[u, ou])) >= 0.20)
            ]
            others = tuple(dict.fromkeys([*mediators, *same_lag_conf]))[:4]
            if others:
                c2, t2, n_ok2 = _lag_regression_t(zw, u, v, lag, cond_lag_cols=others, include_contemp=(lag == 1))
                if n_ok2 >= 24 and (t2 < t_crit - 0.35 or abs(c2) < min_coef * 0.80):
                    continue
                eff_t = t2
            else:
                eff_t = t_st
            # Cochrane-Orcutt AR(1) artifact guard (lag == 1 only):
            # When edges act contemporaneously over AR(1) noise (`z_t = phi*z_{t-1} + b*(x_t - phi*x_{t-1})`),
            # `b_{u_{t-1}}` equals `-phi_v * b_{u_t}`. Defer such pairs to the contemporaneous PC-stable CPDAG
            # instead of locking in a spurious (potentially reversed!) lag-1 edge!
            if lag == 1 and not has_nans and n >= 48:
                y_co = zw[1:, v]
                X_co = np.column_stack([np.ones(n - 1, dtype=np.float64), zw[1:, u], zw[:-1, u], zw[:-1, v]])
                try:
                    b_co = np.linalg.solve(X_co.T @ X_co + np.diag([0.0, 0.25, 0.25, 0.25]), X_co.T @ y_co)
                    b_ut, b_utm1, b_vtm1 = float(b_co[1]), float(b_co[2]), float(b_co[3])
                    if abs(b_ut) >= 0.25 and b_vtm1 >= 0.15 and b_ut * b_utm1 < 0.0:
                        if abs(b_utm1 + b_vtm1 * b_ut) <= 0.14 + 0.25 * abs(b_vtm1 * b_ut):
                            continue
                except np.linalg.LinAlgError:
                    pass
            if half >= lag + 20:
                b1, _, ok1 = _lag_regression_t(zw[:half], u, v, lag, include_contemp=(lag == 1))
                b2, _, ok2 = _lag_regression_t(zw[half:], u, v, lag, include_contemp=(lag == 1))
                if ok1 >= 20 and ok2 >= 20 and b1 * b2 <= 0.0:
                    continue
            confirmed_lags.setdefault((u, v), []).append(lag)
            if eff_t > confirmed_best_t.get((u, v), 0.0):
                confirmed_best_t[(u, v)] = eff_t

    # Step 5: Optional nonlinear delayed edge discovery (abs / quadratic / monotonic Spearman).
    # Pre-screen with fast BLAS correlation on (z, z^2-1, |z|) so zero-signal pairs cost ~0!
    nl_edges: set[tuple[int, int]] = set()
    if check_nonlinear and n >= 80 and d <= 16 and not has_nans:
        max_nl_lag = min(scan_lag, 4)
        zw_sq = np.clip(zw * zw - 1.0, -4.0, 8.0)
        zw_abs = np.abs(zw)
        for lag in range(1, max_nl_lag + 1):
            Bc = zw[lag:] - zw[lag:].mean(axis=0)
            Bn = np.maximum(np.linalg.norm(Bc, axis=0), 1e-9)
            Ac0 = zw[: n - lag] - zw[: n - lag].mean(axis=0)
            R0 = (Ac0.T @ Bc) / (np.maximum(np.linalg.norm(Ac0, axis=0), 1e-9)[:, None] * Bn[None, :])
            Acs = zw_sq[: n - lag] - zw_sq[: n - lag].mean(axis=0)
            Rs = (Acs.T @ Bc) / (np.maximum(np.linalg.norm(Acs, axis=0), 1e-9)[:, None] * Bn[None, :])
            Aca = zw_abs[: n - lag] - zw_abs[: n - lag].mean(axis=0)
            Ra = (Aca.T @ Bc) / (np.maximum(np.linalg.norm(Aca, axis=0), 1e-9)[:, None] * Bn[None, :])
            for u in range(d):
                for v in range(d):
                    if u == v or (u, v) in confirmed_lags or (v, u) in confirmed_lags:
                        continue
                    if abs(float(R0[u, v])) >= 0.22:
                        rho = _spearman_1d(zw[: n - lag, u], zw[lag:, v])
                        if abs(rho) >= 0.28:
                            fz = 0.5 * math.log((1.0 + min(0.999, abs(rho))) / (1.0 - min(0.999, abs(rho)))) * math.sqrt(max(n - lag - 3, 4))
                            if fz >= t_crit + 0.5:
                                confirmed_lags.setdefault((u, v), []).append(lag)
                                confirmed_best_t[(u, v)] = max(confirmed_best_t.get((u, v), 0.0), fz)
                                nl_edges.add((u, v))
                                continue
                    for tf, R_tf in (("sq", Rs), ("abs", Ra)):
                        if abs(float(R_tf[u, v])) < 0.20:
                            continue
                        c_nl, t_nl, ok_nl = _lag_regression_t(zw, u, v, lag, include_contemp=False, nl_transform=tf)
                        if ok_nl >= 40 and t_nl >= t_crit + 1.0 and abs(c_nl) >= 0.22:
                            b1, _, ok1 = _lag_regression_t(zw[:half], u, v, lag, include_contemp=False, nl_transform=tf)
                            b2, _, ok2 = _lag_regression_t(zw[half:], u, v, lag, include_contemp=False, nl_transform=tf)
                            if ok1 >= 20 and ok2 >= 20 and b1 * b2 > 0.0:
                                confirmed_lags.setdefault((u, v), []).append(lag)
                                confirmed_best_t[(u, v)] = max(confirmed_best_t.get((u, v), 0.0), t_nl)
                                nl_edges.add((u, v))
                                break

    # Step 6: Separate genuine feedback pairs (both u->v and v->u confirmed) from directed lag edges.
    lag_edges: set[tuple[int, int]] = set()
    feedback_pairs: set[tuple[int, int]] = set()
    seen_pairs: set[tuple[int, int]] = set()
    for (u, v) in sorted(confirmed_lags):
        pair = (min(u, v), max(u, v))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        if (u, v) in confirmed_lags and (v, u) in confirmed_lags:
            tu = confirmed_best_t[(u, v)]
            tv = confirmed_best_t[(v, u)]
            # Innovation-orthogonality check: true cross-lag feedback loops have weak contemporaneous
            # innovation correlation (`|R_innov| < 0.35`), whereas nonlinear contemporaneous edges
            # under AR(1) leak into BOTH lag directions while keeping high `|R_innov|`!
            r_in = (
                abs(float(R_innov[u, v]))
                if R_innov is not None and np.isfinite(R_innov[u, v]) else None
            )
            if r_in is not None and r_in >= 0.35:
                # Contemporaneous nonlinear bleed: defer to PC-stable CPDAG unless one side dominates strongly.
                if tu >= tv + 3.0 and tu >= t_crit + 1.0:
                    lag_edges.add((u, v))
                elif tv >= tu + 3.0 and tv >= t_crit + 1.0:
                    lag_edges.add((v, u))
                continue
            # Require genuine bidirectional lag strength (reject weak asymmetric AR bleed!).
            if min(tu, tv) >= t_crit and abs(tu - tv) <= 0.55 * max(tu, tv):
                feedback_pairs.add(pair)
            elif tu >= tv + 1.5:
                lag_edges.add((u, v))
            elif tv >= tu + 1.5:
                lag_edges.add((v, u))
            else:
                feedback_pairs.add(pair)
        else:
            # Single-direction candidate: if `lag == 1` ONLY and strong contemporaneous innovation
            # correlation exists, verify reverse lag-1 wasn't barely sub-threshold due to NL bleed!
            ls_uv = confirmed_lags[(u, v)]
            r_in = (
                abs(float(R_innov[u, v]))
                if R_innov is not None and np.isfinite(R_innov[u, v]) else None
            )
            if ls_uv == [1] and r_in is not None and r_in >= 0.40:
                _, t_rev, ok_r = _lag_regression_t(zw, v, u, 1, include_contemp=True)
                if ok_r >= 24 and confirmed_best_t[(u, v)] < t_rev + 2.0:
                    continue
            lag_edges.add((u, v))

    # Build sparse VAR whitened residuals for contemporaneous PC-stable discovery when AR/lag present.
    if best_p == 0 and lag_edges:
        best_p = max(min(ls) for ls in confirmed_lags.values())
    # Empty rows explicitly mean no selected positive-order whitening fit.
    # Existing topology consumers check the residual row count and fall back
    # to their observation-only path. Never return zero-filled observations
    # as innovations merely because a lag-screening order was selected.
    resid_out = best_resid if fitted_order >= 1 else zw[:0].copy()

    return MultiLagResult(
        selected_lag_order=best_p,
        lag_bic_curve=tuple(bic_curve),
        lagged_edges=tuple(sorted(lag_edges)),
        edge_lags={e: tuple(sorted(set(confirmed_lags[e]))) for e in sorted(confirmed_lags)},
        feedback_pairs=tuple(sorted(feedback_pairs)),
        nonlinear_lagged_edges=tuple(sorted(nl_edges & lag_edges)),
        whitened_residuals=resid_out,
        auto_max=auto_max,
        used_irregular_binning=used_bin,
        missing_rows_masked=n_masked,
    )


def _em_factor_analysis_bic(R: np.ndarray, n: int, k: int, *, max_iter: int = 30) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Fit k-factor model `R ≈ L L^T + diag(psi)` via EM; return `(L, psi, bic, rmsea_like)`."""
    d = R.shape[0]
    if k == 0:
        _, ld = np.linalg.slogdet(np.eye(d))
        ll = -0.5 * n * (float(ld) + float(d) + d * math.log(2.0 * math.pi))
        bic = -2.0 * ll + d * math.log(max(n, 2))
        off = R - np.diag(np.diag(R))
        rmsea = float(np.sqrt(np.mean(off * off)))
        return np.zeros((d, 0), dtype=np.float64), np.ones(d, dtype=np.float64), bic, rmsea

    eigvals, eigvecs = np.linalg.eigh(R)
    idx = np.argsort(eigvals)[::-1]
    ev = np.maximum(eigvals[idx[:k]], 1e-4)
    U = eigvecs[:, idx[:k]]
    L = U * np.sqrt(np.maximum(ev - 0.15, 1e-4))[None, :]
    psi = np.clip(np.diag(R) - np.sum(L * L, axis=1), 0.05, 0.98)

    for _ in range(max_iter):
        inv_psi = 1.0 / np.maximum(psi, 1e-4)
        # M = (I + L^T Psi^-1 L)^-1
        LtP = L.T * inv_psi[None, :]
        M = np.linalg.inv(np.eye(k, dtype=np.float64) + LtP @ L)
        W = M @ LtP  # (k, d)
        S_xy = R @ W.T  # (d, k)
        E_zz = M + W @ R @ W.T  # (k, k)
        L_new = S_xy @ np.linalg.inv(E_zz + np.eye(k, dtype=np.float64) * 1e-6)
        psi_new = np.clip(np.diag(R) - np.sum(L_new * S_xy, axis=1), 0.03, 0.99)
        if float(np.max(np.abs(L_new - L))) < 1e-4 and float(np.max(np.abs(psi_new - psi))) < 1e-4:
            L, psi = L_new, psi_new
            break
        L, psi = L_new, psi_new

    Sigma = L @ L.T + np.diag(psi)
    try:
        sign, ld = np.linalg.slogdet(Sigma)
        if sign <= 0:
            return L, psi, math.inf, 1.0
        tr = float(np.trace(np.linalg.solve(Sigma, R)))
    except np.linalg.LinAlgError:
        return L, psi, math.inf, 1.0
    ll = -0.5 * n * (float(ld) + tr + d * math.log(2.0 * math.pi))
    # Free params for orthogonal k-factor model: d*k - k*(k-1)/2 + d
    k_par = d * k - (k * (k - 1)) // 2 + d
    bic = -2.0 * ll + k_par * math.log(max(n, 2))
    resid = R - Sigma
    np.fill_diagonal(resid, 0.0)
    rmsea = float(np.sqrt(np.mean(resid * resid)))
    return L, psi, bic, rmsea


def _find_dense_cliques(adj: list[set[int]]) -> list[tuple[int, ...]]:
    """Find maximal connected cliques of size >= 3 using greedy Bron-Kerbosch pruning."""
    d = len(adj)
    found: set[tuple[int, ...]] = set()

    def _bk(r: set[int], p: set[int], x: set[int]) -> None:
        if len(found) >= 16:
            return
        if not p and not x:
            if len(r) >= 3:
                found.add(tuple(sorted(r)))
            return
        pivot_pool = p | x
        u = max(pivot_pool, key=lambda v: len(adj[v] & p))
        for v in sorted(p - adj[u]):
            _bk(r | {v}, p & adj[v], x & adj[v])
            p = p - {v}
            x = x | {v}

    nodes = set(range(d))
    _bk(set(), nodes, set())
    # Sort largest first, deduplicate strict subsets.
    ordered = sorted(found, key=lambda c: (-len(c), c))
    maximal: list[tuple[int, ...]] = []
    for cl in ordered:
        s_cl = set(cl)
        if not any(s_cl.issubset(set(prev)) for prev in maximal):
            maximal.append(cl)
    return maximal


def discover_normal_latent_factors(
    data_use: np.ndarray,
    adj: list[set[int]],
    selected_dag: set[tuple[int, int]],
    *,
    max_factors: int = 3,
) -> NormalLatentResult:
    """Detect hidden common drivers both globally (MP/FA-BIC) and inside absorbed PC cliques.

    Solves Genesis XV's `0/20` blind spot where PC-stable absorbed a 3-node confounded
    clique `{0, 1, 2}` into direct edges, explaining away the latent shock during naive
    DAG residualization. Combines:
    1. Global non-adjacent residual correlation + Marchenko-Pastur eigenvalue excess.
    2. Global EM Factor Analysis BIC over `k = 0..max_factors` on non-trivial components.
    3. Per-clique 1-factor spectral dominance (`lam_1 / lam_2`), EM factor fit (`rmsea_like`),
       and vanishing-tetrad consistency (`m >= 4`) — distinguishing `LIKELY_LATENT_FACTOR`
       from `EQUIV_CLIQUE_OR_LATENT` (3-node symmetric clique without tetrads).
    """
    data_use = np.asarray(data_use)
    n_obs, d = data_use.shape
    if d < 3 or n_obs < 32:
        return NormalLatentResult((), (), (), 0.0, 0)

    # A common observation mask can itself create near-perfect latent
    # correlations when unavailable values are replaced with zero. Use
    # actual jointly measured rows for the global correlation/eigen screen;
    # each clique below may have more measured rows than the full system.
    complete_rows = np.isfinite(data_use).all(axis=1)
    fully_measured = bool(complete_rows.all())
    clean = data_use if fully_measured else data_use[complete_rows]
    global_n = len(clean)
    R_raw: np.ndarray | None = None
    pairs: list[tuple[int, int, float]] = []
    eig_excess = 0.0

    if global_n >= 32:
        R_raw = np.nan_to_num(np.corrcoef(clean, rowvar=False), nan=0.0)
        np.fill_diagonal(R_raw, 1.0)
        # 1. Non-adjacent measured residual-correlation screen.
        res = np.empty_like(clean)
        pa_map: dict[int, list[int]] = {j: [] for j in range(d)}
        for u, v in selected_dag:
            pa_map[v].append(u)
        for j in range(d):
            ps = pa_map[j]
            if not ps:
                res[:, j] = clean[:, j] - float(np.mean(clean[:, j]))
                continue
            X = np.column_stack([np.ones(global_n, dtype=float), clean[:, ps]])
            reg = np.eye(X.shape[1], dtype=float) * 0.1
            reg[0, 0] = 0.0
            b = np.linalg.solve(X.T @ X + reg, X.T @ clean[:, j])
            res[:, j] = clean[:, j] - X @ b
        R_res = np.nan_to_num(np.corrcoef(res, rowvar=False), nan=0.0)
        np.fill_diagonal(R_res, 1.0)
        eigs_res = np.linalg.eigvalsh(R_res)
        mp_edge = (1.0 + math.sqrt(d / global_n)) ** 2
        eig_excess = max(0.0, float(eigs_res[-1]) - mp_edge)

        n_pairs = max(1, d * (d - 1) // 2)
        z_thr = max(3.5, math.sqrt(2.0 * math.log(n_pairs / 0.02)))
        for i in range(d):
            for j in range(i + 1, d):
                if j in adj[i]:
                    continue
                r_ij = max(-0.99999, min(0.99999, float(R_res[i, j])))
                fz = 0.5 * math.log((1.0 + r_ij) / (1.0 - r_ij)) * math.sqrt(max(global_n - 3, 4))
                if abs(fz) >= z_thr and abs(r_ij) >= 0.25:
                    pairs.append((i, j, round(r_ij, 4)))

    # 2. Per-clique rank-1 latent factor screening (catches absorbed confounded cliques!).
    cliques = _find_dense_cliques(adj)
    # Genesis XVII: Merge overlapping candidate cliques sharing >= 2 nodes whose union still passes
    # strict rank-1 factor diagnostics (fixes PC-stable splitting a 5-node factor into two 4-cliques).
    cand_sets: list[tuple[int, ...]] = list(cliques)
    groups: list[LatentFactorGroup] = []
    bidirected: set[tuple[int, int]] = set()

    def _eval_clique(cl: tuple[int, ...]) -> LatentFactorGroup | None:
        m = len(cl)
        if fully_measured and R_raw is not None:
            sub_R = R_raw[np.ix_(cl, cl)].copy()
            local_n = n_obs
        else:
            observed = data_use[:, cl]
            observed = observed[np.isfinite(observed).all(axis=1)]
            local_n = len(observed)
            if local_n < 32:
                return None
            sub_R = np.nan_to_num(np.corrcoef(observed, rowvar=False), nan=0.0)
        np.fill_diagonal(sub_R, 1.0)
        off_vals = [abs(float(sub_R[a, b])) for a in range(m) for b in range(a + 1, m)]
        if min(off_vals) < 0.35:
            return None
        tri_pos = all(
            float(sub_R[a, b] * sub_R[b, c] * sub_R[a, c]) > 0.0
            for a in range(m) for b in range(a + 1, m) for c in range(b + 1, m)
        )
        if not tri_pos:
            return None
        ev_c = np.sort(np.linalg.eigvalsh(sub_R))[::-1]
        lam1 = float(ev_c[0])
        lam2 = max(float(ev_c[1]), 1e-4)
        ratio = lam1 / lam2
        L1, _psi1, bic1, rmsea1 = _em_factor_analysis_bic(sub_R, local_n, 1)
        _L0, _psi0, bic0, _rmsea0 = _em_factor_analysis_bic(sub_R, local_n, 0)
        bic_gain = bic0 - bic1
        loadings = tuple(float(x) for x in L1[:, 0])
        abs_l = [abs(x) for x in loadings]
        if min(abs_l) < 0.55:
            return None
        tetrad_max: float | None = None
        if m >= 4:
            tets = []
            for a, b, c, e in combinations(range(m), 4):
                tets.append(abs(float(sub_R[a, b] * sub_R[c, e] - sub_R[a, c] * sub_R[b, e])))
                tets.append(abs(float(sub_R[a, b] * sub_R[c, e] - sub_R[a, e] * sub_R[b, c])))
                tets.append(abs(float(sub_R[a, c] * sub_R[b, e] - sub_R[a, e] * sub_R[b, c])))
            tetrad_max = max(tets) if tets else 0.0
        if bic_gain >= 20.0 and rmsea1 <= 0.08 and ratio >= 5.0:
            if m >= 4 and tetrad_max is not None and tetrad_max <= 0.14:
                status = "LIKELY_LATENT_FACTOR"
            elif m == 3 and ratio >= 8.0 and (max(abs_l) - min(abs_l)) <= 0.22:
                status = "EQUIV_CLIQUE_OR_LATENT"
            else:
                return None
            return LatentFactorGroup(
                nodes=cl,
                n_factors=1,
                eigen_top=lam1,
                eigen_second=lam2,
                eigen_ratio=ratio,
                factor_loadings=loadings,
                rmsea_like=rmsea1,
                tetrad_max_abs=tetrad_max,
                confounder_status=status,
                bic_delta_vs_indep=bic_gain,
            )
        return None

    accepted: list[LatentFactorGroup] = []
    for cl in cand_sets:
        g = _eval_clique(cl)
        if g is not None:
            accepted.append(g)

    # Iteratively merge overlapping accepted cliques sharing >= 2 nodes if their union passes 1-factor + tetrad check!
    merged_changed = True
    while merged_changed and len(accepted) >= 2:
        merged_changed = False
        for i in range(len(accepted)):
            si = set(accepted[i].nodes)
            for j in range(i + 1, len(accepted)):
                sj = set(accepted[j].nodes)
                if len(si & sj) >= 2:
                    union = tuple(sorted(si | sj))
                    if len(union) <= 10:
                        gu = _eval_clique(union)
                        if gu is not None and gu.confounder_status == "LIKELY_LATENT_FACTOR":
                            accepted = [accepted[k] for k in range(len(accepted)) if k not in (i, j) and not set(accepted[k].nodes).issubset(set(union))]
                            accepted.append(gu)
                            merged_changed = True
                            break
            if merged_changed:
                break

    accepted.sort(key=lambda g: (-len(g.nodes), g.nodes))
    groups = accepted
    for g in groups:
        cl = g.nodes
        m = len(cl)
        for a in range(m):
            for b in range(a + 1, m):
                bidirected.add((cl[a], cl[b]))

    # 3. Also evaluate global multi-factor BIC only when eigenvalues exceed Marchenko-Pastur edge!
    best_k = 0
    if R_raw is not None and d >= 5 and d <= 24 and eig_excess > 0.15:
        act = [i for i in range(d) if len(adj[i]) >= 2]
        if len(act) >= 4:
            sub_g = R_raw[np.ix_(act, act)].copy()
            np.fill_diagonal(sub_g, 1.0)
            best_bic_g = math.inf
            k_cap = min(max_factors, (len(act) - 1) // 2)
            for k in range(0, k_cap + 1):
                _, _, bic_k, rm_k = _em_factor_analysis_bic(sub_g, global_n, k, max_iter=15)
                if k == 0 or (bic_k < best_bic_g and rm_k <= 0.12):
                    best_bic_g = bic_k
                    best_k = k
    if groups and best_k == 0 and fully_measured:
        best_k = len(groups)

    return NormalLatentResult(
        latent_factor_groups=tuple(groups),
        bidirected_edges=tuple(sorted(bidirected)),
        normal_confounded_pairs=tuple(pairs),
        normal_latent_eigen_excess=float(eig_excess),
        global_n_factors_bic=best_k,
    )
