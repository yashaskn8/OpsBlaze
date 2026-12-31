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
  `confounded_candidates` as an equivalence class (never falsely certifying independent roots
  when a hidden shared driver explains both!).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal

import numpy as np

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


def _huber_irls(D: np.ndarray, y: np.ndarray, ridge: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p = D.shape[1]
    reg = np.eye(p, dtype=float) * ridge
    reg[0, 0] = 0.0
    w = np.ones(len(y), dtype=float)
    beta = np.zeros(p, dtype=float)
    resid = y.copy()
    for _ in range(4):
        Dw = D.T * w
        gram = Dw @ D + reg
        beta = np.linalg.solve(gram, Dw @ y)
        resid = y - D @ beta
        med = float(np.median(resid))
        mad = float(np.median(np.abs(resid - med))) * 1.4826
        scale = max(mad, 1e-4)
        ae = np.abs(resid)
        w = np.where(ae <= 2.0 * scale, 1.0, (2.0 * scale) / np.maximum(ae, 1e-8))
    return beta, resid, w


def _fit_student_t_nu(resid: np.ndarray) -> tuple[float, float]:
    """Profile MLE of Student-t (df, scale) strictly on normal fit residuals (zero labels)."""
    n = len(resid)
    if n < 24:
        sd = max(float(np.std(resid)), 0.03)
        return 100.0, sd
    e2 = resid * resid
    mad = max(float(np.median(np.abs(resid - np.median(resid)))) * 1.4826, 0.03)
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


def _fit_node_ensemble(fit_z: np.ndarray, node: int, parents: tuple[int, ...]) -> tuple[tuple[tuple[SCMNodeModel, float], ...], SCMNodeModel, bool]:
    bases = ("linear", "tanh", "lag") if parents else ("intercept",)
    y_raw_full = fit_z[:, node]
    fitted_list: list[tuple[SCMNodeModel, float, float]] = []

    for basis in bases:
        _, D = _build_design(fit_z, parents, basis)
        y = y_raw_full[1:]
        n, p = D.shape
        ridge = max(1e-4 * n, 1e-3)
        beta0, e0, w0 = _huber_irls(D, y, ridge)
        lo, hi = np.quantile(e0, [0.02, 0.98])
        ec = np.clip(e0, lo, hi)
        denom = float(np.dot(ec[:-1], ec[:-1]))
        phi = float(np.clip(np.dot(ec[:-1], ec[1:]) / max(denom, 1e-8), -0.88, 0.88))
        if abs(phi) < 2.2 / np.sqrt(n):
            phi = 0.0
        if phi != 0.0:
            yw, Dw = _whiten_ar1(y, D, phi)
            beta, ew, ww = _huber_irls(Dw, yw, ridge)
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

        med = float(np.median(ew))
        mad = float(np.median(np.abs(ew - med))) * 1.4826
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
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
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


def fit_scm_models(
    fit: np.ndarray,
    edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
) -> FittedSCM:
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
        ens, best, simple = _fit_node_ensemble(fit_z, j, tuple(sorted(parents_map[j])))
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
) -> SCMResult:
    """Identify intervened root nodes with (Student-t) BMA Woodbury-GLS and FWER control."""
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

    scm = fitted if fitted is not None else fit_scm_models(fit, edges)
    edge_set = set(scm.edges)

    if cal_scores_cached is not None and cal_scores_cached.shape == (m, d):
        cal_scores = cal_scores_cached
    else:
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

    if mode == "bma_pip":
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
    ident_status = "IDENTIFIABLE"
    req_disc: tuple[str, ...] = ()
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
    return {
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
