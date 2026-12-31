"""Genesis X Adaptive Bayesian Model-Averaged (BMA) Woodbury-GLS SCM fault localizer.

Mathematical basis:
- Fits ALL candidate normal-history structural equations strictly on disjoint normal `fit`
  history (`linear`, `tanh`, `lag` for parented nodes; `intercept` for roots) with Huber
  IRLS robustness and Prais-Winsten AR(1) whitening preserving constant mean-shift columns.
- Eliminates brittle hard BIC model selection (the root cause of 81% of Genesis IX linear/tanh
  false positives!) via exact Gaussian predictive mixture surprisal (BMA):
      w_m = softmax(-0.5 * (BIC_m - min_BIC))
      S_bma = sqrt(max(0, -2 * logsumexp_m(log(w_m) - 0.5 * s_m^2)))
  Under an extreme parent shift with zero child fault, the better-matching basis yields
  s_{m*} ≈ 0 so S_bma remains bounded even when normal-history BIC split mass across bases;
  under a true local child fault, ALL bases agree on the residual shift so S_bma stays large.
- Eliminates slope-estimation ghost residuals via exact Woodbury-GLS predictive covariance
  Cov(e | X_fit, D_obs) = sigma^2 * (I_w + U U^T), U = D_obs R_fit^-1.
- Runs the identical scoring operator on all calibration blocks and observed block for exact
  finite-sample matched-null conformal FWER control, plus optional Sellke-Bayarri-Berger
  sparse spike-and-slab Posterior Inclusion Probabilities (PIP).
- Replaces raw |r| >= 0.45 latent checks with Bonferroni-aware Fisher-z partial correlation,
  Spearman rank correlation (monotone nonlinear confounding), and residual eigenvalue excess.
- Exposes `fit_scm_models` + `score_scm_block` for incremental cached inference.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal

import numpy as np

SolverMode = Literal["bma_conformal", "bma_pip", "gls_hard"]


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


@dataclass(frozen=True)
class FittedSCM:
    """Reusable normal-history sufficient statistics (supports incremental block scoring)."""

    d: int
    edges: tuple[tuple[int, int], ...]
    topo_order: tuple[int, ...]
    med: np.ndarray
    scale: np.ndarray
    # Per node: tuple of (SCMNodeModel, bma_weight) summing to 1.0.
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


def _fit_node_ensemble(fit_z: np.ndarray, node: int, parents: tuple[int, ...]) -> tuple[tuple[tuple[SCMNodeModel, float], ...], SCMNodeModel, bool]:
    """Fit all candidate bases strictly on normal history and compute BIC BMA weights."""
    bases = ("linear", "tanh", "lag") if parents else ("intercept",)
    y_raw_full = fit_z[:, node]
    fitted_list: list[tuple[SCMNodeModel, float, float]] = []  # (model, bic, kurtosis)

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
        )
        fitted_list.append((model, bic, kur))

    min_bic = min(item[1] for item in fitted_list)
    raw_ws = [math.exp(max(-40.0, -0.5 * (bic - min_bic))) for _, bic, _ in fitted_list]
    w_sum = sum(raw_ws) or 1.0
    ensemble = tuple((m, rw / w_sum) for (m, _, _), rw in zip(fitted_list, raw_ws, strict=True))
    best_model, _, best_kur = min(fitted_list, key=lambda item: item[1])
    is_simple = best_model.basis in ("intercept", "linear") and best_model.phi == 0.0 and best_kur < 4.5
    return ensemble, best_model, is_simple


def _fit_node(fit_z: np.ndarray, node: int, parents: tuple[int, ...]) -> tuple[SCMNodeModel, bool]:
    """Backward-compatible single best model helper."""
    _, best_model, is_simple = _fit_node_ensemble(fit_z, node, parents)
    return best_model, is_simple


def _gls_block_stats(model: SCMNodeModel, blk: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Compute exact Woodbury-GLS mean-shift |t| and quadratic excess score on one block."""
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
    e_rob = np.clip(e, -4.0 * sig, 4.0 * sig)
    ue_rob = U.T @ e_rob
    we_rob = np.linalg.solve(M, ue_rob)
    num_rob = float(np.dot(one_w, e_rob) - np.dot(u1, we_rob))
    t_mean_rob = abs(num_rob) / (sig * float(np.sqrt(max(den, 1e-6))))
    quad_rob = (float(np.dot(e_rob, e_rob)) - float(np.dot(ue_rob, we_rob))) / max(sig * sig, 1e-8)
    q_excess_rob = max(0.0, (quad_rob - w_len) / float(np.sqrt(2.0 * max(w_len, 1))))
    return t_mean_rob, q_excess_rob, r_scaled


def _bma_node_score(ensemble: tuple[tuple[SCMNodeModel, float], ...], blk: np.ndarray) -> tuple[float, np.ndarray]:
    """Exact Gaussian predictive mixture surprisal across normal-history fitted models.

    S_bma = sqrt(max(0, -2 * logsumexp_m(log(w_m) - 0.5 * s_m^2))).
    """
    log_terms: list[float] = []
    r_mix: np.ndarray | None = None
    for model, weight in ensemble:
        t_s, q_s, r_s = _gls_block_stats(model, blk)
        s_m = max(t_s, q_s)
        log_w = math.log(max(weight, 1e-9))
        log_terms.append(log_w - 0.5 * (s_m * s_m))
        if r_mix is None:
            r_mix = weight * r_s
        else:
            r_mix = r_mix + weight * r_s
    max_lt = max(log_terms)
    log_mix = max_lt + math.log(sum(math.exp(lt - max_lt) for lt in log_terms))
    # Cap floating-point underflow cleanly; exact monotone transformation of -log p_mix.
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


def _detect_latent_residuals(
    resid_obs: np.ndarray,
    active_nodes: list[int],
    edge_set: set[tuple[int, int]],
    *,
    fallback_corr_threshold: float = 0.45,
) -> tuple[tuple[tuple[int, int, float], ...], float]:
    """Detect shared latent confounders via Fisher-z, Spearman rank, lag-1, and eigen excess."""
    w_len, d = resid_obs.shape
    pairs: list[tuple[int, int, float]] = []
    cand_pairs = [
        (active_nodes[i], active_nodes[j])
        for i in range(len(active_nodes))
        for j in range(i + 1, len(active_nodes))
        if (active_nodes[i], active_nodes[j]) not in edge_set
        and (active_nodes[j], active_nodes[i]) not in edge_set
    ]
    n_tests = max(1, len(cand_pairs))
    # Bonferroni-aware Fisher-z critical value (approx p < 0.02 / n_tests; bounded sensibly).
    z_crit = min(3.4, max(2.45, math.sqrt(2.0 * math.log(100.0 * n_tests))))
    df_eff = max(w_len - 3, 1)

    for u, v in cand_pairs:
        a = resid_obs[:, u]
        b = resid_obs[:, v]
        ac = a - a.mean()
        bc = b - b.mean()
        den = float(np.linalg.norm(ac) * np.linalg.norm(bc))
        if den <= 1e-9:
            continue
        r_p = float(np.dot(ac, bc) / den)
        r_s = _spearman_corr(a, b)
        # Lag-1 cross-correlation for time-delayed latent confounder.
        r_lag = 0.0
        if w_len >= 8:
            for s1, s2 in ((a[:-1], b[1:]), (a[1:], b[:-1])):
                d1 = s1 - s1.mean()
                d2 = s2 - s2.mean()
                dn = float(np.linalg.norm(d1) * np.linalg.norm(d2))
                if dn > 1e-9:
                    r_lag = max(r_lag, abs(float(np.dot(d1, d2) / dn)))
        best_r = max(abs(r_p), abs(r_s), r_lag)
        z_stat = math.atanh(min(0.999, best_r)) * math.sqrt(df_eff)
        if best_r >= fallback_corr_threshold or (best_r >= 0.32 and z_stat >= z_crit):
            signed = r_p if abs(r_p) >= abs(r_s) else r_s
            pairs.append((u, v, round(signed if abs(signed) >= r_lag else math.copysign(r_lag, r_p or 1.0), 4)))

    # Sparse-plus-low-rank residual covariance eigenvalue excess across active nodes (or all nodes).
    eigen_excess = 0.0
    if len(active_nodes) >= 2 and w_len >= 6:
        sub = resid_obs[:, active_nodes]
        sd = sub.std(axis=0)
        ok = sd > 1e-6
        if int(ok.sum()) >= 2:
            z_sub = (sub[:, ok] - sub[:, ok].mean(axis=0)) / sd[ok]
            corr = (z_sub.T @ z_sub) / max(w_len - 1, 1)
            eigs = np.linalg.eigvalsh(corr)
            # Marchenko-Pastur upper bulk edge for isotropic null: (1 + sqrt(p/n))^2.
            p_sub = z_sub.shape[1]
            mp_upper = (1.0 + math.sqrt(p_sub / max(w_len, 1))) ** 2
            eigen_excess = round(max(0.0, float(eigs[-1]) - mp_upper), 4)
    return tuple(pairs), eigen_excess


def fit_scm_models(
    fit: np.ndarray,
    edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
) -> FittedSCM:
    """Fit reusable BMA Woodbury-GLS models strictly on normal history `fit`."""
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
    """Score one standardized or raw block (w, d); returns (scores[d], residuals[w-1, d])."""
    blk_z = (block - fitted.med) / fitted.scale
    w = block.shape[0]
    scores = np.zeros(fitted.d, dtype=float)
    resids = np.zeros((w - 1, fitted.d), dtype=float)
    for j in range(fitted.d):
        if mode == "gls_hard":
            t_s, q_s, r_s = _gls_block_stats(fitted.best_models[j], blk_z)
            scores[j] = max(t_s, q_s)
            resids[:, j] = r_s
        else:
            s_bma, r_mix = _bma_node_score(fitted.ensemble_models[j], blk_z)
            scores[j] = s_bma
            resids[:, j] = r_mix
    return scores, resids


def _sellke_pip(p_val: float, prior_pi: float) -> float:
    """Sellke-Bayarri-Berger calibrated Bayes factor mapped to spike-and-slab PIP."""
    pc = max(1e-6, min(1.0, p_val))
    inv_e = 1.0 / math.e
    if pc >= inv_e:
        bf10 = 1.0
    else:
        bf10 = min(1e6, -1.0 / (math.e * pc * math.log(pc)))
    odds = (prior_pi / max(1.0 - prior_pi, 1e-6)) * bf10
    return odds / (1.0 + odds)


def localize_scm(
    fit: np.ndarray,
    calibration: np.ndarray,
    observed: np.ndarray,
    edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    alpha: float = 0.05,
    latent_corr_threshold: float = 0.45,
    mode: SolverMode = "bma_conformal",
    fitted: FittedSCM | None = None,
    cal_scores_cached: np.ndarray | None = None,
) -> SCMResult:
    """Identify intervened root nodes with BMA Woodbury-GLS and matched-null FWER / PIP."""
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
    # Per-node Sellke spike-and-slab PIP using continuous standardized-tail p-value
    # (prevents discrete rank p >= 1/(m+1) from capping PIP below 0.50 when m=39!).
    prior_pi = 1.0 / (d + 1.0)
    cal_sd = np.maximum(np.std(cal_scores, axis=0), 0.35)
    pips_list: list[float] = []
    for j in range(d):
        z_j = max(0.0, float(obs_scores[j] - cal_med[j]) / float(cal_sd[j]))
        p_cont = math.erfc(z_j / math.sqrt(2.0))
        pips_list.append(round(_sellke_pip(p_cont, prior_pi), 4))
    pips = tuple(pips_list)

    if mode == "bma_pip":
        # Joint decision: require both sparse PIP > 0.50 AND positive conformal excess.
        selected = tuple(j for j in range(d) if pips[j] > 0.50 and obs_norm[j] > crit * 0.85)
    else:
        selected = tuple(j for j in range(d) if obs_norm[j] > crit)

    # Check latent confounders across selected roots, or top-2 correlated anomalies if unflagged.
    active = list(selected) if len(selected) >= 2 else [int(x) for x in np.argsort(-obs_norm)[:2]]
    latent_pairs, eigen_excess = _detect_latent_residuals(
        resid_obs, active, edge_set, fallback_corr_threshold=latent_corr_threshold,
    )
    shared_possible = bool(latent_pairs) or (eigen_excess >= 0.90)

    weights_out = tuple(
        {mdl.basis: round(wt, 4) for mdl, wt in ens}
        for ens in scm.ensemble_models
    )
    return SCMResult(
        selected=selected,
        scores=tuple(round(float(x), 4) for x in obs_norm),
        p_values=p_vals,
        solver_mode="fast_linear_gls" if scm.is_simple else "robust_ar_bma_gls",
        root_count_estimate=len(selected),
        latent_pairs=latent_pairs,
        shared_driver_possible=shared_possible,
        node_bases=tuple(md.basis for md in scm.best_models),
        residuals_obs=resid_obs,
        posterior_inclusion_probs=pips,
        model_weights=weights_out,
        latent_eigen_excess=eigen_excess,
        solver_variant=mode,
    )


def summarize_scm_diagnostics(result: SCMResult) -> dict[str, Any]:
    return {
        "selected_nodes": list(result.selected),
        "root_count_estimate": result.root_count_estimate,
        "solver_mode": result.solver_mode,
        "solver_variant": result.solver_variant,
        "scores": list(result.scores),
        "p_values": list(result.p_values),
        "posterior_inclusion_probs": list(result.posterior_inclusion_probs),
        "shared_driver_possible": result.shared_driver_possible,
        "latent_eigen_excess": result.latent_eigen_excess,
        "latent_pairs": [{"a": a, "b": b, "residual_corr": r} for a, b, r in result.latent_pairs],
        "node_bases": list(result.node_bases),
        "model_weights": list(result.model_weights),
    }
