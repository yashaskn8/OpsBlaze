"""Genesis XI Adaptive Student-t BMA Woodbury-GLS SCM multi-root fault localizer.

Mathematical basis:
- Fits ALL candidate normal-history structural equations strictly on disjoint normal `fit`
  history (`linear`, `tanh`, `lag` for parented nodes; `intercept` for roots) with Huber
  IRLS robustness and Prais-Winsten AR(1) whitening preserving constant mean-shift columns.
- Estimates per-node residual tail heaviness `nu` strictly on normal `fit` residuals via 1D
  profile MLE of the exact Student-t log-likelihood over `nu in (3, 4, 6, 10, 20, 100)`.
- For heavy-tailed nodes (`nu < 15`), computes the exact Student-t Generalized Likelihood
  Ratio (GLR) mean-shift statistic on Woodbury-projected residuals (removing parent-shift
  slope uncertainty FIRST, then smoothly downweighting isolated t_3/t_4 spikes without
  erasing sustained interventions or exploding calibration maxima!).
- For Gaussian nodes (`nu >= 15`), retains exact Woodbury-GLS `max(t_mean, q_excess)`.
- Eliminates brittle hard BIC model selection via exact Gaussian/Student-t predictive
  mixture surprisal (BMA):
      w_m = softmax(-0.5 * (BIC_m - min_BIC))
      S_bma = sqrt(max(0, -2 * logsumexp_m(log(w_m) - 0.5 * s_m^2)))
- Detects latent confounders via Bonferroni Fisher-z, Spearman rank, lag-1 cross-correlation,
  and Marchenko-Pastur eigenvalue excess. When `suppress_confounded_roots=True`, non-adjacent
  significantly correlated selected pairs are withheld from certified `selected` and emitted in
  `confounded_candidates` as an equivalence class. This legacy screen misses shared drivers.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
from statistics import NormalDist
from typing import Any, Literal

import numpy as np

from backend.investigator.rank_statistics import average_ranks_1d

SolverMode = Literal["bma_conformal", "bma_student_t", "bma_pip", "gls_hard"]


@dataclass(frozen=True)
class SCMNodeModel:
    node: int
    parents: tuple[int, ...]
    basis: str  # "intercept" | "linear" | "tanh" | "lag"
    beta: np.ndarray
    r_inv: np.ndarray
    phi: float
    sigma: float
    has_lag: bool
    bic: float = 0.0
    nu: float = 100.0
    t_scale: float = 1.0


@dataclass(frozen=True)
class FittedSCM:
    """Reusable normal-history sufficient statistics (supports incremental block scoring)."""

    d: int
    edges: tuple[tuple[int, int], ...]
    topo_order: tuple[int, ...]
    med: np.ndarray
    scale: np.ndarray
    ensemble_models: tuple[tuple[tuple[SCMNodeModel, float], ...], ...]
    best_models: tuple[SCMNodeModel, ...]
    is_simple: bool
    extended_bases: bool = False
    experimental_structure: bool = False
    history_digest: bytes = field(default=b"", repr=False)
    normal_parent_models: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class SCMResult:
    selected: tuple[int, ...]
    scores: tuple[float, ...]
    p_values: tuple[float, ...]
    solver_mode: str
    root_count_estimate: int
    latent_pairs: tuple[tuple[int, int, float], ...]
    shared_driver_possible: bool
    node_bases: tuple[str, ...]
    residuals_obs: np.ndarray
    posterior_inclusion_probs: tuple[float, ...] = ()
    model_weights: tuple[dict[str, float], ...] = ()
    latent_eigen_excess: float = 0.0
    solver_variant: str = "bma_conformal"
    confounded_candidates: tuple[int, ...] = ()
    node_nus: tuple[float, ...] = ()
    credible_root_sets: tuple[dict[str, Any], ...] = ()
    # Genesis XII: Explicit 3-tier causal identifiability separation
    anomaly_nodes: tuple[int, ...] = ()
    plausible_hypotheses: tuple[dict[str, Any], ...] = ()
    identifiability_status: str = "IDENTIFIABLE"
    latent_bayes_factors: tuple[dict[str, Any], ...] = ()
    required_discriminating_evidence: tuple[str, ...] = ()
    localized_nodes: tuple[int, ...] = ()
    independent_certified: bool = False
    shared_factor_evidence: dict[str, float | bool] | None = None
    # Genesis XIV: Incomplete/corrupted topology hypothesis provenance (default empty)
    graph_hypothesis: str = "declared"
    topology_uncertainty: dict[str, Any] | None = None


def _build_design(data: np.ndarray, parents: tuple[int, ...], basis: str) -> tuple[np.ndarray, np.ndarray]:
    if not parents:
        n = data.shape[0]
        return data[1:], np.ones((n - 1, 1), dtype=float)
    p = list(parents)
    y = data[1:]
    cur = data[1:, p]
    if basis == "lag":
        D = np.column_stack([np.ones(len(y), dtype=float), cur, data[:-1, p]])
        return y, D
    if basis == "tanh":
        D = np.column_stack([np.ones(len(y), dtype=float), np.tanh(cur)])
        return y, D
    if basis == "softsign":
        D = np.column_stack([np.ones(len(y), dtype=float), 2.0 * cur / (1.0 + np.abs(cur))])
        return y, D
    if basis == "hinge":
        D = np.column_stack([np.ones(len(y), dtype=float), cur, np.maximum(cur, 0.0)])
        return y, D
    D = np.column_stack([np.ones(len(y), dtype=float), cur])
    return y, D


def _whiten_ar1(y: np.ndarray, D: np.ndarray, phi: float) -> tuple[np.ndarray, np.ndarray]:
    if phi == 0.0:
        return y, D
    root = float(np.sqrt(max(1.0 - phi * phi, 1e-6)))
    yw = np.empty_like(y)
    yw[0] = root * y[0]
    yw[1:] = y[1:] - phi * y[:-1]
    Dw = np.empty_like(D)
    Dw[0] = root * D[0]
    Dw[1:] = D[1:] - phi * D[:-1]
    return yw, Dw


def _fast_med_mad(x: np.ndarray) -> tuple[float, float]:
    """Fast 1D median and MAD avoiding np.median's _ureduce/issubdtype overhead."""
    n = x.shape[0]
    if n == 0:
        return 0.0, 0.0
    h = n >> 1
    part = np.partition(x, h if n & 1 else (h - 1, h))
    med = float(part[h]) if (n & 1) else 0.5 * (float(part[h - 1]) + float(part[h]))
    ad = np.abs(x - med)
    part2 = np.partition(ad, h if n & 1 else (h - 1, h))
    mad = float(part2[h]) if (n & 1) else 0.5 * (float(part2[h - 1]) + float(part2[h]))
    return med, mad * 1.4826


def _fast_median_axis1(a: np.ndarray) -> np.ndarray:
    n = a.shape[1]
    h = n >> 1
    p = np.partition(a, h if n & 1 else (h - 1, h), axis=1)
    return p[:, h] if (n & 1) else 0.5 * (p[:, h - 1] + p[:, h])


def _huber_irls(
    D: np.ndarray, y: np.ndarray, ridge: float, *, early_stop: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p = D.shape[1]
    reg = np.eye(p, dtype=float) * ridge
    reg[0, 0] = 0.0
    w = np.ones(len(y), dtype=float)
    beta = np.zeros(p, dtype=float)
    resid = y.copy()
    for it_i in range(4):
        Dw = D.T * w
        gram = Dw @ D + reg
        beta = np.linalg.solve(gram, Dw @ y)
        resid = y - D @ beta
        _, mad = _fast_med_mad(resid)
        scale = max(mad, 1e-4)
        ae = np.abs(resid)
        w_new = np.where(ae <= 2.0 * scale, 1.0, (2.0 * scale) / np.maximum(ae, 1e-8))
        if early_stop and it_i == 0 and float(np.min(w_new)) >= 0.999:
            w = w_new
            break
        if early_stop and it_i >= 1 and float(np.max(np.abs(w_new - w))) < 1e-3:
            w = w_new
            break
        w = w_new
    return beta, resid, w


def _fit_student_t_nu(resid: np.ndarray) -> tuple[float, float]:
    """Profile MLE of Student-t (df, scale) strictly on normal fit residuals (zero labels)."""
    n = len(resid)
    if n < 24:
        sd = max(float(np.std(resid)), 0.03)
        return 100.0, sd
    e2 = resid * resid
    _, mad_s = _fast_med_mad(resid)
    mad = max(mad_s, 0.03)
    # Fast Gaussian short-circuit: when excess kurtosis is low and max |e|/mad < 4, nu=100 always wins.
    s2_raw = float(np.mean(e2))
    if s2_raw > 1e-8 and float(np.max(e2)) < 16.0 * mad * mad:
        kurt = float(np.mean(e2 * e2)) / (s2_raw * s2_raw)
        if kurt < 3.8:
            return 100.0, max(math.sqrt(s2_raw), 0.03)
    best_ll = -1e18
    best_nu = 100.0
    best_s = mad
    for nu in (3.0, 4.0, 6.0, 10.0, 20.0, 100.0):
        s2 = mad * mad
        for _ in range(4):
            w = (nu + 1.0) / (nu + e2 / max(s2, 1e-8))
            s2 = max(float(np.mean(w * e2)), 1e-4)
        const = math.lgamma(0.5 * (nu + 1.0)) - math.lgamma(0.5 * nu) - 0.5 * math.log(nu * math.pi * s2)
        ll = n * const - 0.5 * (nu + 1.0) * float(np.sum(np.log1p(e2 / (nu * s2))))
        if ll > best_ll:
            best_ll = ll
            best_nu = nu
            best_s = math.sqrt(s2)
    return best_nu, max(best_s, 0.03)


def _fit_node_ensemble(
    fit_z: np.ndarray, node: int, parents: tuple[int, ...], *,
    extended_bases: bool = False, experimental_structure: bool = False,
) -> tuple[tuple[tuple[SCMNodeModel, float], ...], SCMNodeModel, bool]:
    bases = ("linear", "tanh", "softsign", "hinge", "lag") if (parents and extended_bases) else (("linear", "tanh", "lag") if parents else ("intercept",))
    y_raw_full = fit_z[:, node]
    fitted_list: list[tuple[SCMNodeModel, float, float]] = []
    skip_extra_nl = False

    for basis in bases:
        if skip_extra_nl and basis in ("softsign", "hinge"):
            continue
        _, D = _build_design(fit_z, parents, basis)
        y = y_raw_full[1:]
        n, p = D.shape
        ridge = max(1e-4 * n, 1e-3)
        beta0, e0, w0 = _huber_irls(D, y, ridge, early_stop=experimental_structure)
        lo, hi = np.quantile(e0, [0.02, 0.98])
        ec = np.clip(e0, lo, hi)
        denom = float(np.dot(ec[:-1], ec[:-1]))
        phi = float(np.clip(np.dot(ec[:-1], ec[1:]) / max(denom, 1e-8), -0.88, 0.88))
        if abs(phi) < 2.2 / np.sqrt(n):
            phi = 0.0
        if phi != 0.0:
            yw, Dw = _whiten_ar1(y, D, phi)
            beta, ew, ww = _huber_irls(Dw, yw, ridge, early_stop=experimental_structure)
        else:
            yw, Dw, beta, ew, ww = y, D, beta0, e0, w0

        nu, t_scale = _fit_student_t_nu(ew)
        # Student-t profile BIC when heavy-tailed; Gaussian robust BIC otherwise.
        if nu < 15.0:
            s2 = t_scale * t_scale
            const = math.lgamma(0.5 * (nu + 1.0)) - math.lgamma(0.5 * nu) - 0.5 * math.log(nu * math.pi * s2)
            ll = n * const - 0.5 * (nu + 1.0) * float(np.sum(np.log1p((ew * ew) / (nu * s2))))
            bic = -2.0 * ll + (p + (1 if phi != 0.0 else 0) + 1) * math.log(n)
        else:
            rss = float(np.sum(ww * ew * ew)) / max(float(np.sum(ww)), 1.0)
            bic = n * math.log(max(rss, 1e-10)) + (p + (1 if phi != 0.0 else 0)) * math.log(n) * 1.15

        _, mad = _fast_med_mad(ew)
        sd = float(np.std(ew))
        sigma = max(min(sd, 1.35 * max(mad, 1e-4)), mad, 0.03)
        reg = np.eye(p, dtype=float) * ridge
        reg[0, 0] = 0.0
        gram = (Dw.T * ww) @ Dw + reg
        chol = np.linalg.cholesky(gram)
        r_inv = np.linalg.inv(chol).T
        kur = float(np.mean((ew / max(sigma, 1e-6)) ** 4)) if len(ew) else 3.0
        model = SCMNodeModel(
            node=node,
            parents=parents,
            basis=basis,
            beta=beta,
            r_inv=r_inv,
            phi=phi,
            sigma=sigma,
            has_lag=(basis == "lag"),
            bic=bic,
            nu=nu,
            t_scale=t_scale,
        )
        fitted_list.append((model, bic, kur))
        # Adaptive basis pruning: if linear residuals are near-Gaussian with weak nonlinear
        # parent correlation, skip softsign/hinge refits. This is an approximation.
        if experimental_structure and extended_bases and basis == "linear" and parents and nu >= 15.0 and kur < 4.5:
            e_n = ew / max(sigma, 1e-6)
            e_norm = float(np.linalg.norm(e_n)) + 1e-9
            max_nl_r = 0.0
            for pi in parents:
                xp = fit_z[1:, pi]
                for nl_v in (np.tanh(xp), np.abs(xp)):
                    nc = nl_v - float(np.mean(nl_v))
                    dn = float(np.linalg.norm(nc)) * e_norm
                    if dn > 1e-9:
                        rv = abs(float(np.dot(nc, e_n)) / dn)
                        max_nl_r = max(max_nl_r, rv)
            if max_nl_r < 0.12:
                skip_extra_nl = True

    min_bic = min(item[1] for item in fitted_list)
    raw_ws = [math.exp(max(-40.0, -0.5 * (bic - min_bic))) for _, bic, _ in fitted_list]
    w_sum = sum(raw_ws) or 1.0
    ensemble = tuple((m, rw / w_sum) for (m, _, _), rw in zip(fitted_list, raw_ws, strict=True))
    best_model, _, best_kur = min(fitted_list, key=lambda item: item[1])
    is_simple = best_model.basis in ("intercept", "linear") and best_model.phi == 0.0 and best_kur < 4.5 and best_model.nu >= 15.0
    return ensemble, best_model, is_simple


def _fit_node(fit_z: np.ndarray, node: int, parents: tuple[int, ...]) -> tuple[SCMNodeModel, bool]:
    _, best_model, is_simple = _fit_node_ensemble(fit_z, node, parents)
    return best_model, is_simple


def _student_t_shift_llr(e: np.ndarray, one_w: np.ndarray, nu: float, s: float, pred_inflation: float) -> float:
    """Exact Student-t GLR sqrt(2*(ll(delta_hat)-ll(0))) adjusted for Woodbury variance."""
    s2 = max(s * s * pred_inflation, 1e-6)
    e2 = e * e
    # Initialize delta at weighted median ratio so single extreme spikes cannot derail Newton.
    mask = np.abs(one_w) > 1e-4
    if not mask.any():
        return 0.0
    delta = float(np.median(e[mask] / one_w[mask]))
    for _ in range(5):
        r = e - delta * one_w
        w = (nu + 1.0) / (nu + (r * r) / s2)
        den = float(np.dot(w * one_w, one_w))
        if den <= 1e-9:
            break
        delta = float(np.dot(w * one_w, e) / den)
    r1 = e - delta * one_w
    llr = (nu + 1.0) * float(np.sum(np.log1p(e2 / (nu * s2)) - np.log1p((r1 * r1) / (nu * s2))))
    return math.sqrt(max(0.0, llr))


def _gls_block_stats(model: SCMNodeModel, blk: np.ndarray, *, use_student_t: bool = False) -> tuple[float, float, np.ndarray]:
    """Compute Woodbury-GLS (or Student-t GLR on heavy-tailed nodes) block scores."""
    _, D = _build_design(blk, model.parents, model.basis)
    y = blk[1:, model.node]
    yw, Dw = _whiten_ar1(y, D, model.phi)
    ones = np.ones(len(y), dtype=float)
    if model.phi != 0.0:
        one_w = np.empty_like(ones)
        one_w[0] = float(np.sqrt(max(1.0 - model.phi * model.phi, 1e-6)))
        one_w[1:] = 1.0 - model.phi
    else:
        one_w = ones

    e = yw - Dw @ model.beta
    U = Dw @ model.r_inv
    p = U.shape[1]
    M = np.eye(p, dtype=float) + U.T @ U
    u1 = U.T @ one_w
    w1 = np.linalg.solve(M, u1)
    den = float(np.dot(one_w, one_w) - np.dot(u1, w1))
    sig = model.sigma
    w_len = len(e)
    r_scaled = e / max(sig, 1e-6)

    if use_student_t and model.nu < 15.0:
        # Remove beta-estimation component induced by parent shifts via exact Woodbury projection.
        ue = U.T @ e
        we = np.linalg.solve(M, ue)
        e_proj = e - U @ we
        one_norm = float(np.dot(one_w, one_w))
        pred_inflation = max(1.0, one_norm / max(den, 1e-4))
        t_glr = _student_t_shift_llr(e_proj, one_w, model.nu, model.t_scale, pred_inflation)
        # Also include robust rank/trimmed sign-mean statistic to catch weak AR-correlated shifts.
        s_eff = model.t_scale * math.sqrt(pred_inflation)
        e_trim = np.clip(e_proj, -3.5 * s_eff, 3.5 * s_eff)
        t_trim = abs(float(np.dot(one_w, e_trim))) / (s_eff * math.sqrt(max(one_norm, 1e-6)))
        return max(t_glr, t_trim), t_glr, r_scaled

    e_rob = np.clip(e, -4.0 * sig, 4.0 * sig)
    ue_rob = U.T @ e_rob
    we_rob = np.linalg.solve(M, ue_rob)
    num_rob = float(np.dot(one_w, e_rob) - np.dot(u1, we_rob))
    t_mean_rob = abs(num_rob) / (sig * float(np.sqrt(max(den, 1e-6))))
    quad_rob = (float(np.dot(e_rob, e_rob)) - float(np.dot(ue_rob, we_rob))) / max(sig * sig, 1e-8)
    q_excess_rob = max(0.0, (quad_rob - w_len) / float(np.sqrt(2.0 * max(w_len, 1))))
    return t_mean_rob, q_excess_rob, r_scaled


def _bma_node_score(
    ensemble: tuple[tuple[SCMNodeModel, float], ...],
    blk: np.ndarray,
    *,
    use_student_t: bool = False,
) -> tuple[float, np.ndarray]:
    log_terms: list[float] = []
    r_mix: np.ndarray | None = None
    for model, weight in ensemble:
        t_s, q_s, r_s = _gls_block_stats(model, blk, use_student_t=use_student_t)
        s_m = max(t_s, q_s)
        log_w = math.log(max(weight, 1e-9))
        log_terms.append(log_w - 0.5 * (s_m * s_m))
        r_mix = (weight * r_s) if r_mix is None else (r_mix + weight * r_s)
    max_lt = max(log_terms)
    log_mix = max_lt + math.log(sum(math.exp(lt - max_lt) for lt in log_terms))
    surprisal = math.sqrt(max(0.0, -2.0 * log_mix))
    assert r_mix is not None
    return surprisal, r_mix


def _spearman_corr(a: np.ndarray, b: np.ndarray) -> float:
    ra = average_ranks_1d(a)
    rb = average_ranks_1d(b)
    ra -= ra.mean()
    rb -= rb.mean()
    den = float(np.linalg.norm(ra) * np.linalg.norm(rb))
    return float(np.dot(ra, rb) / den) if den > 1e-9 else 0.0


def _latent_pair_bayes_factor(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float, float]:
    """BIC/Jeffreys log-Bayes-factor comparing H_latent (rho!=0) vs H_indep (rho==0).

    Uses Winsorized residuals AND requires sign agreement between Pearson and Spearman
    so isolated heavy-tail spikes cannot fabricate false latent confounding.
    Returns (log_bf10, r_pearson_rob, r_spearman, r_signed_eff).
    """
    n = len(a)
    if n < 8:
        return -10.0, 0.0, 0.0, 0.0
    # Robust symmetric Winsorization at +/-3.2 MAD suppresses heavy-tail spike correlation.
    def _win(v: np.ndarray) -> np.ndarray:
        med = float(np.median(v))
        mad = max(float(np.median(np.abs(v - med))) * 1.4826, 1e-6)
        return np.clip(v - med, -3.2 * mad, 3.2 * mad)

    aw = _win(a)
    bw = _win(b)
    dn = float(np.linalg.norm(aw) * np.linalg.norm(bw))
    r_p = float(np.dot(aw, bw) / dn) if dn > 1e-9 else 0.0
    r_s = _spearman_corr(a, b)
    # Reject opposite-sign noise artifacts; use smaller-magnitude conservative agreement!
    if r_p * r_s <= 0.0:
        return -5.0, r_p, r_s, 0.0
    r_eff = math.copysign(min(abs(r_p), abs(r_s)), r_p)
    r2 = min(0.995, r_eff * r_eff)
    # Exact BIC approximation to log BF_10 for bivariate correlation vs independence.
    log_bf = -0.5 * n * math.log(1.0 - r2) - 0.5 * math.log(n)
    return log_bf, r_p, r_s, r_eff


def _detect_latent_residuals(
    resid_obs: np.ndarray,
    active_nodes: list[int],
    edge_set: set[tuple[int, int]],
    *,
    fallback_corr_threshold: float = 0.45,
) -> tuple[tuple[tuple[int, int, float], ...], float, tuple[dict[str, Any], ...]]:
    w_len, _ = resid_obs.shape
    pairs: list[tuple[int, int, float]] = []
    bf_records: list[dict[str, Any]] = []
    cand_pairs = [
        (active_nodes[i], active_nodes[j])
        for i in range(len(active_nodes))
        for j in range(i + 1, len(active_nodes))
        if (active_nodes[i], active_nodes[j]) not in edge_set
        and (active_nodes[j], active_nodes[i]) not in edge_set
    ]
    n_tests = max(1, len(cand_pairs))
    z_crit = min(3.4, max(2.45, math.sqrt(2.0 * math.log(100.0 * n_tests))))
    df_eff = max(w_len - 3, 1)

    for u, v in cand_pairs:
        a = resid_obs[:, u]
        b = resid_obs[:, v]
        log_bf, r_p, r_s, r_eff = _latent_pair_bayes_factor(a, b)
        r_lag = 0.0
        if w_len >= 8:
            for s1, s2 in ((a[:-1], b[1:]), (a[1:], b[:-1])):
                d1 = s1 - np.median(s1)
                d2 = s2 - np.median(s2)
                dn = float(np.linalg.norm(d1) * np.linalg.norm(d2))
                if dn > 1e-9:
                    r_lag = max(r_lag, abs(float(np.dot(d1, d2) / dn)))
        best_r = max(abs(r_eff), r_lag)
        z_stat = math.atanh(min(0.999, best_r)) * math.sqrt(df_eff)
        bf_10 = round(math.exp(max(-20.0, min(20.0, log_bf))), 3)
        # Positive Bayesian evidence for latent common cause (log BF_10 > 0) OR strong lag/corr.
        is_latent = (log_bf > 0.0 and abs(r_eff) >= 0.35) or (r_lag >= max(fallback_corr_threshold, 0.48) and z_stat >= z_crit)
        if is_latent:
            signed = r_eff if abs(r_eff) >= r_lag else math.copysign(r_lag, r_p or 1.0)
            pairs.append((u, v, round(signed, 4)))
            bf_records.append({
                "a": u, "b": v,
                "r_pearson_robust": round(r_p, 4),
                "r_spearman": round(r_s, 4),
                "r_lag1": round(r_lag, 4),
                "log_bf_latent_vs_indep": round(log_bf, 4),
                "bf_10": bf_10,
                "posterior_latent_equal_prior": round(1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, log_bf)))), 4),
            })

    eigen_excess = 0.0
    if len(active_nodes) >= 2 and w_len >= 6:
        sub = resid_obs[:, active_nodes]
        sd = sub.std(axis=0)
        ok = sd > 1e-6
        if int(ok.sum()) >= 2:
            z_sub = (sub[:, ok] - sub[:, ok].mean(axis=0)) / sd[ok]
            corr = (z_sub.T @ z_sub) / max(w_len - 1, 1)
            eigs = np.linalg.eigvalsh(corr)
            p_sub = z_sub.shape[1]
            mp_upper = (1.0 + math.sqrt(p_sub / max(w_len, 1))) ** 2
            eigen_excess = round(max(0.0, float(eigs[-1]) - mp_upper), 4)
    return tuple(pairs), eigen_excess, tuple(bf_records)


def _history_digest(fit: np.ndarray) -> bytes:
    digest = hashlib.sha256(str((fit.shape, fit.dtype.str)).encode())
    digest.update(np.ascontiguousarray(fit))
    return digest.digest()


def fit_scm_models(
    fit: np.ndarray,
    edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    extended_bases: bool = False,
    experimental_structure: bool = False,
) -> FittedSCM:
    if type(experimental_structure) is not bool:
        raise ValueError("experimental_structure must be boolean")
    if fit.ndim != 2 or not np.isfinite(fit).all():
        raise ValueError("fit must be a finite 2D array (n, d)")
    n, d = fit.shape
    if n < 32 or d < 2:
        raise ValueError("incompatible fit array dimensions")
    parents_map: dict[int, set[int]] = {i: set() for i in range(d)}
    edge_set: set[tuple[int, int]] = set()
    for u, v in edges:
        if u == v or not (0 <= u < d and 0 <= v < d):
            raise ValueError("invalid DAG edge")
        parents_map[v].add(u)
        edge_set.add((u, v))
    try:
        topo_order = tuple(TopologicalSorter(parents_map).static_order())
    except CycleError as exc:
        raise ValueError("cyclic influence graph") from exc

    med = np.median(fit, axis=0)
    mad = np.median(np.abs(fit - med), axis=0) * 1.4826
    sd = fit.std(axis=0, dtype=float)
    scale = np.maximum(np.where(mad > 1e-6, np.minimum(sd, 1.4 * mad), sd), 1e-6)
    fit_z = (fit - med) / scale

    ensembles = []
    bests = []
    all_simple = True
    for j in range(d):
        ens, best, simple = _fit_node_ensemble(
            fit_z, j, tuple(sorted(parents_map[j])),
            extended_bases=extended_bases, experimental_structure=experimental_structure,
        )
        ensembles.append(ens)
        bests.append(best)
        all_simple = all_simple and simple
    return FittedSCM(
        d=d,
        edges=tuple(sorted(edge_set)),
        topo_order=topo_order,
        med=med,
        scale=scale,
        ensemble_models=tuple(ensembles),
        best_models=tuple(bests),
        is_simple=all_simple,
        extended_bases=extended_bases, history_digest=_history_digest(fit),
        experimental_structure=experimental_structure,
    )


def _refit_changed_nodes(
    base: FittedSCM,
    fit: np.ndarray,
    new_edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    extended_bases: bool = False,
    ensemble_cache: dict[tuple[int, tuple[int, ...]], tuple] | None = None,
) -> FittedSCM:
    """Reuse fitted node ensembles whose parent tuples are unchanged (exact equivalence)."""
    d = base.d
    new_set = set(new_edges)
    if new_set == set(base.edges):
        return base
    parents_map: dict[int, set[int]] = {i: set() for i in range(d)}
    for u, v in new_set:
        if u == v or not (0 <= u < d and 0 <= v < d):
            raise ValueError("invalid DAG edge")
        parents_map[v].add(u)
    try:
        topo_order = tuple(TopologicalSorter(parents_map).static_order())
    except CycleError as exc:
        raise ValueError("cyclic influence graph") from exc

    fit_z = (fit - base.med) / base.scale
    ensembles = list(base.ensemble_models)
    bests = list(base.best_models)
    all_simple = True
    for j in range(d):
        pa_new = tuple(sorted(parents_map[j]))
        if pa_new != base.best_models[j].parents:
            key = j, pa_new
            entry = ensemble_cache.get(key) if ensemble_cache is not None else None
            if entry is None:
                entry = _fit_node_ensemble(
                    fit_z, j, pa_new, extended_bases=extended_bases,
                    experimental_structure=base.experimental_structure,
                )
                if ensemble_cache is not None and len(ensemble_cache) < 64:
                    ensemble_cache[key] = entry
            ens, best, simple = entry
            ensembles[j] = ens
            bests[j] = best
            all_simple = all_simple and simple
        else:
            bm = base.best_models[j]
            all_simple = all_simple and (bm.basis in ("intercept", "linear") and bm.phi == 0.0 and bm.nu >= 15.0)
    return FittedSCM(
        d=d,
        edges=tuple(sorted(new_set)),
        topo_order=topo_order,
        med=base.med,
        scale=base.scale,
        ensemble_models=tuple(ensembles),
        best_models=tuple(bests),
        is_simple=all_simple,
        extended_bases=extended_bases,
        experimental_structure=base.experimental_structure,
        history_digest=base.history_digest,
    )


def score_scm_block(
    fitted: FittedSCM,
    block: np.ndarray,
    *,
    mode: SolverMode = "bma_conformal",
) -> tuple[np.ndarray, np.ndarray]:
    blk_z = (block - fitted.med) / fitted.scale
    w = block.shape[0]
    scores = np.zeros(fitted.d, dtype=float)
    resids = np.zeros((w - 1, fitted.d), dtype=float)
    use_st = mode == "bma_student_t"
    for j in range(fitted.d):
        if mode == "gls_hard":
            t_s, q_s, r_s = _gls_block_stats(fitted.best_models[j], blk_z, use_student_t=False)
            scores[j] = max(t_s, q_s)
            resids[:, j] = r_s
        else:
            s_bma, r_mix = _bma_node_score(fitted.ensemble_models[j], blk_z, use_student_t=use_st)
            scores[j] = s_bma
            resids[:, j] = r_mix
    return scores, resids


def _sellke_pip(p_val: float, prior_pi: float) -> float:
    pc = max(1e-6, min(1.0, p_val))
    inv_e = 1.0 / math.e
    bf10 = 1.0 if pc >= inv_e else min(1e6, -1.0 / (math.e * pc * math.log(pc)))
    odds = (prior_pi / max(1.0 - prior_pi, 1e-6)) * bf10
    return odds / (1.0 + odds)


def _credible_root_sets(pips: tuple[float, ...], selected: tuple[int, ...], confounded: tuple[int, ...]) -> tuple[dict[str, Any], ...]:
    """Compute bounded approximate posterior credible sets under conditional independence."""
    if confounded:
        return (
            {"roots": [], "explanation": "latent_common_cause_on_confounded_candidates", "candidates": list(confounded), "mass": 0.50},
            {"roots": sorted(set(selected) | set(confounded)), "explanation": "independent_simultaneous_faults", "candidates": [], "mass": 0.50},
        )
    cand = sorted(range(len(pips)), key=lambda j: (-pips[j], j))[:4]
    sets: list[dict[str, Any]] = []
    # Enumerate top 16 subsets over the 4 highest-PIP nodes.
    for mask in range(1 << len(cand)):
        sub = tuple(cand[i] for i in range(len(cand)) if mask & (1 << i))
        prob = 1.0
        for i, j in enumerate(cand):
            prob *= pips[j] if (mask & (1 << i)) else (1.0 - pips[j])
        sets.append({"roots": list(sub), "mass": round(prob, 4)})
    sets.sort(key=lambda item: (-item["mass"], len(item["roots"]), item["roots"]))
    return tuple(sets[:4])


def _shift_evidence(
    model: SCMNodeModel, history: np.ndarray, blocks: np.ndarray,
) -> tuple[float, np.ndarray, np.ndarray, np.ndarray]:
    """Fit-only log evidence and block Student-t locations with slope uncertainty."""
    nu, scale = model.nu, model.t_scale
    _, design = _build_design(history, model.parents, model.basis)
    y, design = _whiten_ar1(history[1:, model.node], design, model.phi)
    err = (y - design @ model.beta) / scale
    # Put Gaussian-like and heavy-tailed models on the same normalized likelihood.
    const = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - math.log(scale * math.sqrt(nu * math.pi))
    log_weight = len(y) * const - 0.5 * (nu + 1) * np.log1p(err**2 / nu).sum()
    log_weight -= 0.5 * (design.shape[1] + int(model.phi != 0)) * math.log(len(y))

    n, w, d = blocks.shape
    _, flat = _build_design(blocks.reshape(-1, d), model.parents, model.basis)
    # Discard the first row of EACH block to prevent lags from crossing boundaries.
    design = flat[np.arange(n * w).reshape(n, w)[:, 1:] - 1]
    residual = blocks[:, 1:, model.node] - design @ model.beta
    loading = np.ones(w - 1)
    if model.phi:
        for values in (design, residual):
            values[:, 1:] -= model.phi * values[:, :-1]
            values[:, 0] *= math.sqrt(1 - model.phi**2)
        loading[0] = math.sqrt(1 - model.phi**2)
        loading[1:] -= model.phi
    location = _fast_median_axis1(residual / loading)
    for _ in range(5):
        z = (residual - location[:, None] * loading) / scale
        weights = loading / (nu + z * z)
        location = (weights * residual).sum(axis=1) / (weights @ loading)
    # Delta method for the block mean. Add predictive uncertainty ONCE instead
    # of first shrinking the intervention itself towards the null.
    total = float(loading @ loading)
    influence = (loading @ design) @ model.r_inv / total
    variance = scale**2 * (nu + 3) / (nu + 1) * (1 / total + (influence**2).sum(axis=1))
    return float(log_weight), location, variance, residual / model.sigma


def _shared_factor(
    innovations: np.ndarray, m: int, nodes: tuple[int, ...], shifts: np.ndarray,
) -> dict[str, float | bool] | None:
    """Assess excess variance along the fitted shift direction on intact blocks.

    A rank-one disturbance raises this projected variance even when a short
    window has weak sample correlation. Direction and nodes are data-selected,
    so the tail rank is descriptive, never a test proving independence.
    """
    if len(nodes) < 2:
        return None
    x = innovations[:m + 1, :, list(nodes)]
    clipped = np.clip(x - np.median(x, axis=1, keepdims=True), -4, 4)
    projection = clipped @ np.sign(shifts[list(nodes)]) / math.sqrt(len(nodes))
    energy = projection.var(axis=1, ddof=1)
    halves = np.array_split(projection, 2, axis=1)
    return {
        "variance": float(energy[m]),
        "normal_median": float(np.median(energy[:m])),
        "rank_tail": float((1 + np.count_nonzero(energy[:m] >= energy[m])) / (m + 1)),
        "both_halves_elevated": all(
            len(part[m]) >= 2 and part[m].var(ddof=1) > np.median(part[:m].var(axis=1, ddof=1))
            for part in halves
        ),
    }


_NodeEvidence = tuple[np.ndarray, np.ndarray, np.ndarray, SCMNodeModel, dict[str, float]]


def _partial_identification(
    scm: FittedSCM, fit: np.ndarray, calibration: np.ndarray, observed: np.ndarray,
    alpha: float, windows: dict[int, np.ndarray] | None,
    *,
    graph_hypothesis: str = "declared",
    topology_uncertainty: dict[str, Any] | None = None,
    empirical_restoration_gates: bool = False,
    node_cache: dict[tuple[int, tuple[int, ...]], _NodeEvidence] | None = None,
    competitor: bool = False,
) -> SCMResult:
    """Separate local changes from independent origin under unknown common inputs."""
    if windows is None:
        windows = {}
    if not isinstance(windows, dict) or len(windows) > scm.d:
        raise ValueError("expected at most one isolation window per node")
    for j, block in windows.items():
        if (
            type(j) is not int or not 0 <= j < scm.d or not isinstance(block, np.ndarray)
            or block.shape != observed.shape or block.dtype.kind not in "fiu" or not np.isfinite(block).all()
        ):
            raise ValueError("invalid isolation node or block")
    m, w, d = calibration.shape
    blocks = np.concatenate((calibration, observed[None], *(block[None] for block in windows.values())))
    blocks = (blocks - scm.med) / scm.scale
    history = (fit - scm.med) / scm.scale
    effects = np.empty((len(blocks), d))
    variance = np.empty_like(effects)
    residuals = np.empty((len(blocks), w - 1, d))
    weights_out = []
    best = []
    for j, ensemble in enumerate(scm.ensemble_models):
        key = (j, ensemble[0][0].parents)
        cached = node_cache.get(key) if node_cache is not None else None
        if cached is None:
            rows = [_shift_evidence(model, history, blocks) for model, _ in ensemble]
            log_w, means, variances, innovations = (np.stack(items) for items in zip(*rows, strict=True))
            weights = np.exp(log_w - log_w.max())
            weights /= weights.sum()
            effect = weights @ means
            # Include both within- and between-structure prediction uncertainty.
            var = weights @ (variances + (means - effect)**2)
            residual = np.tensordot(weights, innovations, axes=1)
            chosen = ensemble[int(weights.argmax())][0]
            output = {md.basis: round(float(p), 5) for (md, _), p in zip(ensemble, weights, strict=True)}
            cached = effect, var, residual, chosen, output
            if node_cache is not None:
                node_cache[key] = cached
        effects[:, j], variance[:, j], residuals[:, :, j], chosen, output = cached
        best.append(chosen)
        weights_out.append(output)
    scores = np.abs(effects) / np.sqrt(variance)
    if not np.isfinite(scores).all() or not np.isfinite(residuals).all():
        raise ValueError("non-finite shift estimates")
    # Joint calibration on intact blocks preserves cross-node dependence.
    maxima = scores[:m].max(axis=1)
    cal_sorted = np.sort(maxima)
    k_q = min(m - 1, max(0, int(math.ceil((m + 1) * (1.0 - alpha))) - 1))
    cal_emp_crit = float(cal_sorted[k_q])
    p_values = (1 + (maxima[:, None] >= scores[m]).sum(axis=0)) / (m + 1)
    critical = NormalDist().inv_cdf(1 - alpha / (2 * d))
    localized = tuple(j for j in range(d) if p_values[j] <= alpha and scores[m, j] >= critical)
    # Pair diagnostics affect reporting only. Factor vetoes must still be
    # evaluated whenever a competing graph could support a restoration.
    pairs, eigen, factors = ((), 0.0, ()) if competitor else _detect_latent_residuals(residuals[m], list(localized), set())
    factor = _shared_factor(residuals, m, localized, effects[m]) if windows or not competitor else None
    # An arbitrary constant common driver with loadings equal to the fitted
    # shifts has exactly the same observational law as separate location shifts.
    # Even infinite data of that kind cannot distinguish these explanations.
    certified = (
        len(localized) >= 2 and set(windows) == set(localized)
        and not (factor and factor["rank_tail"] <= alpha and factor["both_halves_elevated"])
    )
    if certified:
        for i, j in enumerate(windows, start=m + 1):
            expected = effects[m].copy()
            expected[j] = 0
            other = [node for node in localized if node != j]
            delta = np.abs(effects[i] - expected)
            consistent = delta <= critical * np.sqrt(variance[i] + variance[m])
            if empirical_restoration_gates:
                # Calibrated heavy-tail gate: require non-target shocks to exceed BOTH
                # Gaussian Bonferroni floor and empirical (1-alpha) calibration quantile;
                # untouched nodes must remain above max(critical, cal_emp_crit) rather than
                # an uncalibrated worst single outlier in 39 blocks.
                nonloc_hit = any(scores[i, k] >= max(critical, cal_emp_crit) for k in range(d) if k not in localized)
                other_dropped = np.any(scores[i, other] <= max(critical, cal_emp_crit))
                target_bad = scores[i, j] >= max(critical, cal_emp_crit)
            else:
                nonloc_hit = any(scores[i, k] >= critical for k in range(d) if k not in localized)
                other_dropped = np.any(scores[i, other] <= max(critical, float(maxima.max())))
                target_bad = scores[i, j] >= critical
            # Require positive evidence of recovery, persistent untouched shifts
            # and no new anomaly. Failure to reject zero alone is insufficient.
            if (
                not consistent.all() or target_bad or np.ptp(blocks[i, :, j]) == 0
                or np.any(delta[list(localized)] >= 0.5 * np.abs(effects[m, list(localized)]))
                or other_dropped
                or nonloc_hit
            ):
                certified = False
                break
    unresolved = len(localized) > 1 and not certified
    status = "AMBIGUOUS_LATENT_CONFOUNDING" if unresolved else "IDENTIFIABLE"
    required = ("node_specific_restoration_with_other_drivers_unchanged",) if unresolved else ()
    if alpha * (m + 1) < 1:
        status = "INSUFFICIENT_CALIBRATION"
        required = ("additional_disjoint_normal_blocks",)
    candidates = list(localized)
    alternatives = (
        {"hypothesis": "shared_exogenous_input", "affected_nodes": candidates},
        {"hypothesis": "independent_simultaneous_faults", "affected_nodes": candidates},
    ) if unresolved else ({"hypothesis": "localized_shifts", "affected_nodes": candidates},)
    return SCMResult(
        selected=() if unresolved else localized, localized_nodes=localized, anomaly_nodes=localized,
        independent_certified=certified, root_count_estimate=0 if unresolved else len(localized),
        identifiability_status=status, shared_driver_possible=unresolved,
        confounded_candidates=localized if unresolved else (), plausible_hypotheses=alternatives,
        credible_root_sets=({"roots": []}, {"roots": candidates}) if unresolved else ({"roots": candidates},),
        required_discriminating_evidence=required, shared_factor_evidence=factor,
        solver_mode="student_t_bma_location", solver_variant="partial_identification",
        scores=tuple(float(x) for x in scores[m]), p_values=tuple(float(x) for x in p_values),
        node_bases=tuple(md.basis for md in best), node_nus=tuple(md.nu for md in best),
        residuals_obs=residuals[m].copy(), latent_pairs=pairs, latent_bayes_factors=factors,
        latent_eigen_excess=eigen, model_weights=tuple(weights_out),
        graph_hypothesis=graph_hypothesis, topology_uncertainty=topology_uncertainty,
    )


def localize_scm(
    fit: np.ndarray,
    calibration: np.ndarray,
    observed: np.ndarray,
    edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    alpha: float = 0.05,
    latent_corr_threshold: float = 0.45,
    suppression_corr_threshold: float = 0.62,
    mode: SolverMode = "bma_conformal",
    fitted: FittedSCM | None = None,
    cal_scores_cached: np.ndarray | None = None,
    suppress_confounded_roots: bool = False,
    partial_identification: bool = False,
    isolation_windows: dict[int, np.ndarray] | None = None,
    discover_topology: bool = False,
    extended_bases: bool = False,
    empirical_restoration_gates: bool = False,
    experimental_structure: bool = False,
) -> SCMResult:
    """Locate shifts with BMA and separate tentative shifts from causal conclusions.

    In the optional partial-identification mode, isolation_windows[j] is a
    pre-collected block after restoring ONLY j's local fault mechanism. Parent
    inputs and any common causes must still operate. A sensor clamp, coincident
    infrastructure repair or observation from a different regime is inadmissible.
    The trusted caller must establish this design. Nothing here acts on a system.
    The experimental graph ranker and abbreviated robust fitting require explicit
    opt-in. All discovery modes withhold unsupported structural conclusions.
    """
    if fit.ndim != 2 or calibration.ndim != 3 or observed.ndim != 2:
        raise ValueError("expected fit (n, d), calibration (m, w, d), observed (w, d)")
    if not np.isfinite(fit).all() or not np.isfinite(calibration).all() or not np.isfinite(observed).all():
        raise ValueError("non-finite values in SCM inputs")
    n, d = fit.shape
    m, w, dc = calibration.shape
    if dc != d or observed.shape != (w, d) or n < 32 or m < 19 or w < 4:
        raise ValueError("incompatible SCM array dimensions")
    if not 0.001 <= alpha <= 0.25:
        raise ValueError("alpha must be in [0.001, 0.25]")
    if type(experimental_structure) is not bool:
        raise ValueError("experimental_structure must be boolean")
    if mode not in ("bma_conformal", "bma_student_t", "bma_pip", "gls_hard"):
        raise ValueError("unsupported SCM solver mode")
    if fitted is not None and fitted.experimental_structure != experimental_structure:
        raise ValueError("fitted model and experimental_structure option disagree")

    if discover_topology:
        if mode != "bma_student_t" or not suppress_confounded_roots or not partial_identification:
            raise ValueError("discover_topology requires gated partial_identification Student-t mode")
        from backend.investigator.topology_inference import infer_topology_hypotheses

        topo = infer_topology_hypotheses(fit, observed, edges, experimental_structure=experimental_structure)
        fitted_matches_ext = (
            fitted is not None
            and fitted.d == d
            and fitted.history_digest == _history_digest(fit)
            and fitted.extended_bases == extended_bases
        )
        # Share bounded normal-history models only within the caller's fitted
        # object. Calibration, observation and restoration data never persist.
        ensemble_cache = {}
        if fitted_matches_ext and fitted is not None:
            ensemble_cache = fitted.normal_parent_models
            scm_use = _refit_changed_nodes(
                fitted, fit, topo.selected_edges, extended_bases=extended_bases, ensemble_cache=ensemble_cache,
            )
        else:
            scm_use = fit_scm_models(
                fit, topo.selected_edges, extended_bases=extended_bases, experimental_structure=experimental_structure,
            )
        # Incident information belongs only to this call.
        topo_summary = topo.to_summary()
        node_cache: dict[tuple[int, tuple[int, ...]], _NodeEvidence] = {}

        def evaluate(model: FittedSCM) -> SCMResult:
            return _partial_identification(
                model, fit, calibration, observed, alpha, isolation_windows,
                graph_hypothesis=topo.graph_hypothesis, topology_uncertainty=topo_summary,
                empirical_restoration_gates=empirical_restoration_gates, node_cache=node_cache,
                competitor=model is not scm_use,
            )

        primary = evaluate(scm_use)
        alternatives = [g for g in topo.competing_graphs if g != topo.selected_edges]
        alt_sets = []
        consistent = True
        for graph in alternatives:
            try:
                candidate = _refit_changed_nodes(
                    scm_use, fit, graph, extended_bases=extended_bases, ensemble_cache=ensemble_cache,
                )
                result = evaluate(candidate)
            except (ValueError, np.linalg.LinAlgError, FloatingPointError):
                # A failed fit is a gap in coverage, never affirmative evidence.
                continue
            alt_sets.append(list(result.localized_nodes))
            consistent &= result.selected == primary.selected
        explored = len(alt_sets)
        generated_complete = explored == len(alternatives)
        complete = generated_complete and not topo.graph_generation_truncated
        agreement = generated_complete and all(nodes == list(primary.localized_nodes) for nodes in alt_sets)
        # The proof is conditional on this fitted skeleton and constraints.
        # Feedback and latent alternatives are outside the DAG family.
        supported = (
            complete and agreement and consistent and topo_summary["full_equivalence_class_coverage"]
            and not topo.feedback_pairs
            and not topo.normal_confounded_pairs and not topo.latent_factor_groups
        )
        topo_summary.update(
            graph_invariant_localized=agreement,
            competing_localized_sets=alt_sets,
            explored_competing_graphs=explored, total_competing_graphs=len(alternatives),
            generated_graphs_explored=explored, generated_graphs_total=len(alternatives),
            generated_complete=generated_complete, invariance_complete=complete,
            root_set_invariance_proven=bool(supported and primary.identifiability_status == "IDENTIFIABLE"),
            invariance_scope="FITTED_DAG_EXTENSIONS" if complete else "BOUNDED_SAMPLE_ONLY",
            unique_node_parent_scores=len(node_cache),
        )
        if supported or primary.identifiability_status != "IDENTIFIABLE":
            return primary
        return replace(
            primary, selected=(), independent_certified=False, root_count_estimate=0,
            identifiability_status="AMBIGUOUS_MARKOV_EQUIVALENCE",
            required_discriminating_evidence=("orientation_discriminating_intervention_across_competing_graphs",),
        )

    scm = fitted if fitted is not None else fit_scm_models(
        fit, edges, extended_bases=extended_bases, experimental_structure=experimental_structure,
    )
    # An explicitly supplied normal-history model is valid only for the
    # exact history, declared DAG, and basis configuration of this call.
    # The legacy solver and partial-identification path share this contract.
    if fitted is not None and (
        scm.d != d
        or set(scm.edges) != set(edges)
        or scm.extended_bases != extended_bases
        or not np.array_equal(scm.med, np.median(fit, axis=0))
        or scm.history_digest != _history_digest(fit)
    ):
        raise ValueError("inconsistent fitted history or topology")
    if partial_identification:
        if mode != "bma_student_t" or not suppress_confounded_roots:
            raise ValueError("partial identification requires gated Student-t inference")
        # Legacy cache holds different statistics and cannot calibrate the new score.
        return _partial_identification(
            scm, fit, calibration, observed, alpha, isolation_windows,
            empirical_restoration_gates=empirical_restoration_gates,
        )
    if isolation_windows is not None:
        raise ValueError("isolation windows require partial identification")
    edge_set = set(scm.edges)

    # The legacy ndarray API has no binding to calibration bytes, fitted
    # history/topology, or score mode. Keep accepting this argument for
    # compatibility, but never treat anonymous scores as calibration evidence.
    # Recompute even a same-shape, apparently finite cache.
    cal_scores = np.zeros((m, d), dtype=float)
    for k in range(m):
        sc_k, _ = score_scm_block(scm, calibration[k], mode=mode)
        cal_scores[k] = sc_k
    obs_scores, resid_obs = score_scm_block(scm, observed, mode=mode)

    cal_med = np.median(cal_scores, axis=0)
    cal_q75 = np.quantile(cal_scores, 0.75, axis=0)
    cal_q25 = np.quantile(cal_scores, 0.25, axis=0)
    cal_iqr = np.maximum(cal_q75 - cal_q25, 0.35)
    cal_norm = (cal_scores - cal_med) / cal_iqr
    obs_norm = (obs_scores - cal_med) / cal_iqr

    cal_max = np.sort(cal_norm.max(axis=1))
    k_idx = min(m - 1, max(0, int(math.ceil((m + 1) * (1.0 - alpha))) - 1))
    crit = float(cal_max[k_idx])

    p_vals = tuple(
        round(float((1 + int(np.sum(cal_max >= obs_norm[j]))) / (m + 1)), 5)
        for j in range(d)
    )
    prior_pi = 1.0 / (d + 1.0)
    cal_sd = np.maximum(np.std(cal_scores, axis=0), 0.35)
    pips = tuple(
        round(_sellke_pip(math.erfc(max(0.0, float(obs_scores[j] - cal_med[j]) / float(cal_sd[j])) / math.sqrt(2.0)), prior_pi), 4)
        for j in range(d)
    )

    # The smallest attainable conformal rank p-value is 1/(m+1).
    # Clipping the empirical critical index to the final calibration row
    # must not fabricate an alpha-level localization below that resolution.
    insufficient_calibration = alpha < 1.0 / (m + 1)
    if insufficient_calibration:
        raw_selected = ()
    elif mode == "bma_pip":
        raw_selected = tuple(j for j in range(d) if pips[j] > 0.50 and obs_norm[j] > crit * 0.85)
    else:
        raw_selected = tuple(j for j in range(d) if obs_norm[j] > crit)

    active = list(raw_selected) if len(raw_selected) >= 2 else [int(x) for x in np.argsort(-obs_norm)[:2]]
    latent_pairs, eigen_excess, bf_records = _detect_latent_residuals(
        resid_obs, active, edge_set, fallback_corr_threshold=latent_corr_threshold,
    )
    shared_possible = bool(latent_pairs) or (eigen_excess >= 0.90)

    # Genesis XII Explicit Causal-Identifiability Gate:
    # Separates (1) anomaly_nodes, (2) plausible_hypotheses, (3) certified `selected` roots.
    # Whenever Bayesian model comparison favors H_latent over H_indep (log BF_10 > 0) for a
    # co-selected non-adjacent pair, NEVER certify those nodes as independent originating roots!
    confounded: tuple[int, ...] = ()
    selected = raw_selected
    ident_status = "INSUFFICIENT_CALIBRATION" if insufficient_calibration else "IDENTIFIABLE"
    req_disc: tuple[str, ...] = ("additional_disjoint_normal_blocks",) if insufficient_calibration else ()
    plausible_hyps: list[dict[str, Any]] = []

    if suppress_confounded_roots and bf_records:
        raw_set = set(raw_selected)
        # Count all non-adjacent co-selected pairs for exact Bonferroni multiplicity control.
        n_co_sel_pairs = max(
            1,
            sum(
                1
                for i in range(len(raw_selected))
                for j in range(i + 1, len(raw_selected))
                if (raw_selected[i], raw_selected[j]) not in edge_set
                and (raw_selected[j], raw_selected[i]) not in edge_set
            ),
        )
        # Jeffreys (1961) substantial-evidence threshold: BF_10 >= 3 * n_co_sel_pairs.
        jeffreys_log_thr = math.log(3.0) + math.log(n_co_sel_pairs)
        drop_nodes: set[int] = set()
        for rec in bf_records:
            u, v = int(rec["a"]), int(rec["b"])
            if u in raw_set and v in raw_set and float(rec["log_bf_latent_vs_indep"]) >= jeffreys_log_thr:
                drop_nodes.add(u)
                drop_nodes.add(v)
        if drop_nodes:
            confounded = tuple(sorted(drop_nodes))
            selected = tuple(j for j in raw_selected if j not in drop_nodes)
            ident_status = "AMBIGUOUS_LATENT_CONFOUNDING"
            req_disc = (
                "shared_infrastructure_dependency_edge_discovery",
                "targeted_intervention_or_isolation_check_on_confounded_pair",
                "longer_baseline_and_cross_environment_residual_window",
            )
            max_bf_rec = max(bf_records, key=lambda r: float(r["log_bf_latent_vs_indep"]))
            plausible_hyps = [
                {
                    "hypothesis": "latent_common_cause_on_confounded_candidates",
                    "affected_nodes": list(confounded),
                    "posterior_weight_equal_prior": max_bf_rec["posterior_latent_equal_prior"],
                    "log_bf_vs_independent": max_bf_rec["log_bf_latent_vs_indep"],
                    "bonferroni_threshold": round(jeffreys_log_thr, 4),
                },
                {
                    "hypothesis": "independent_simultaneous_faults",
                    "affected_nodes": list(raw_selected),
                    "posterior_weight_equal_prior": round(1.0 - float(max_bf_rec["posterior_latent_equal_prior"]), 4),
                    "log_bf_vs_independent": 0.0,
                    "bonferroni_threshold": round(jeffreys_log_thr, 4),
                },
            ]
    elif raw_selected:
        plausible_hyps = [
            {
                "hypothesis": "observed_intervened_roots",
                "affected_nodes": list(raw_selected),
                "posterior_weight_equal_prior": 1.0,
                "log_bf_vs_independent": 0.0,
            }
        ]

    weights_out = tuple({mdl.basis: round(wt, 4) for mdl, wt in ens} for ens in scm.ensemble_models)
    nus_out = tuple(round(md.nu, 1) for md in scm.best_models)
    cred_sets = _credible_root_sets(pips, selected, confounded)

    return SCMResult(
        selected=selected,
        scores=tuple(round(float(x), 4) for x in obs_norm),
        p_values=p_vals,
        solver_mode="fast_linear_gls" if scm.is_simple else ("robust_ar_student_t_bma_gls" if mode == "bma_student_t" else "robust_ar_bma_gls"),
        root_count_estimate=len(selected),
        latent_pairs=latent_pairs,
        shared_driver_possible=shared_possible,
        node_bases=tuple(md.basis for md in scm.best_models),
        residuals_obs=resid_obs,
        posterior_inclusion_probs=pips,
        model_weights=weights_out,
        latent_eigen_excess=eigen_excess,
        solver_variant=mode,
        confounded_candidates=confounded,
        node_nus=nus_out,
        credible_root_sets=cred_sets,
        anomaly_nodes=raw_selected,
        plausible_hypotheses=tuple(plausible_hyps),
        identifiability_status=ident_status,
        latent_bayes_factors=bf_records,
        required_discriminating_evidence=req_disc,
        localized_nodes=raw_selected,
    )


def student_t_shift_score(pre: np.ndarray, post: np.ndarray, *, nu: float = 4.0) -> float:
    """Robust Student-t GLR shift score for telemetry metric series (no hardcoded service names)."""
    pre_f = pre[np.isfinite(pre)]
    post_f = post[np.isfinite(post)]
    if len(pre_f) < 10 or len(post_f) < 5:
        return 0.0
    med = float(np.median(pre_f))
    mad = float(np.median(np.abs(pre_f - med))) * 1.4826
    iqr = float(np.quantile(pre_f, 0.75) - np.quantile(pre_f, 0.25))
    base_mag = float(np.quantile(np.abs(pre_f), 0.75))
    scale = max(iqr, mad, 0.05 * base_mag, 1e-6)
    r0 = (post_f - med) / scale
    delta = float(np.median(r0))
    for _ in range(4):
        w = (nu + 1.0) / (nu + (r0 - delta) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        delta = float(np.sum(w * r0) / den)
    llr = (nu + 1.0) * float(np.sum(np.log1p((r0 * r0) / nu) - np.log1p(((r0 - delta) ** 2) / nu)))
    return math.sqrt(max(0.0, llr))


def student_t_effect_score(pre: np.ndarray, post: np.ndarray, *, nu: float = 4.0) -> float:
    """Robust Student-t effect-size score: |delta_MLE| scaled by sustained inlier support.

    Unlike Student-t GLR (`sqrt(sum log(1 + r^2/nu))`), which logarithmically saturates for
    1000-sigma sustained shifts and lets 200-sigma downstream callers tie/beat the root, the
    redescending Student-t MLE `|delta_hat|` stays linearly faithful to true shift magnitude
    while rejecting isolated extreme spikes and weighting by post-window persistence.
    Zero hardcoded service names or dataset assumptions.
    """
    pre_f = pre[np.isfinite(pre)]
    post_f = post[np.isfinite(post)]
    if len(pre_f) < 10 or len(post_f) < 5:
        return 0.0
    med = float(np.median(pre_f))
    mad = float(np.median(np.abs(pre_f - med))) * 1.4826
    iqr = float(np.quantile(pre_f, 0.75) - np.quantile(pre_f, 0.25))
    base_mag = float(np.quantile(np.abs(pre_f), 0.75))
    scale = max(iqr, mad, 0.05 * base_mag, 1e-6)
    r0 = (post_f - med) / scale
    delta = float(np.median(r0))
    for _ in range(5):
        w = (nu + 1.0) / (nu + (r0 - delta) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        delta = float(np.sum(w * r0) / den)
    # Effective sustained support: reject sporadic bursts where only a tiny tail shifts.
    persist = float(np.mean(np.abs(r0) >= 2.0))
    return abs(delta) * math.sqrt(max(persist, 0.0))


def summarize_scm_diagnostics(result: SCMResult) -> dict[str, Any]:
    summary = {
        "selected_nodes": list(result.selected),
        "anomaly_nodes": list(result.anomaly_nodes),
        "confounded_candidates": list(result.confounded_candidates),
        "identifiability_status": result.identifiability_status,
        "plausible_hypotheses": list(result.plausible_hypotheses),
        "latent_bayes_factors": list(result.latent_bayes_factors),
        "required_discriminating_evidence": list(result.required_discriminating_evidence),
        "root_count_estimate": result.root_count_estimate,
        "solver_mode": result.solver_mode,
        "solver_variant": result.solver_variant,
        "scores": list(result.scores),
        "p_values": list(result.p_values),
        "posterior_inclusion_probs": list(result.posterior_inclusion_probs),
        "credible_root_sets": list(result.credible_root_sets),
        "shared_driver_possible": result.shared_driver_possible,
        "latent_eigen_excess": result.latent_eigen_excess,
        "latent_pairs": [{"a": a, "b": b, "residual_corr": r} for a, b, r in result.latent_pairs],
        "node_bases": list(result.node_bases),
        "node_nus": list(result.node_nus),
        "model_weights": list(result.model_weights),
    }
    if result.solver_variant == "partial_identification":
        summary.update(localized_nodes=list(result.localized_nodes), independent_certified=result.independent_certified)
        summary["shared_factor_evidence"] = result.shared_factor_evidence
    return summary
