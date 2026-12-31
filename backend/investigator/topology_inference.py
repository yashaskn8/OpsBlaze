"""Probabilistic CPDAG + sparse-shift topology inference for incomplete/corrupted SCM graphs.

Strictly read-only and label-free:
- Separates normal-history structural discovery (PC-stable order-independent skeleton, lag-1
  contemporaneous-conditioned cross-lag discovery, exact conditional-BIC unshielded collider
  orientation, Meek R1-R3 propagation) from optional incident-window Markov-equivalence breaking.
- Preserves competing Markov-equivalent graph hypotheses (`competing_graphs`), explicitly
  distinguishing contemporaneous vs lagged edges (`lagged_edges`, `contemporaneous_edges`),
  feedback candidates (`feedback_pairs`), and normal-history latent confounding signals
  (`normal_confounded_pairs`, `normal_latent_eigen_excess`).
- Uses Empirical-Bayes (Beta-Binomial) trust in declared edge orientations computed strictly
  from agreed vs contradicted `fit`-only directed edges (`cpdag_directed`).
- Tracks `orientation_used_obs` and supports `orientation_split=True` cross-fitting so
  downstream calibration never mistakes post-selection orientation for independent evidence.
- Because normal `fit` contains no incident-time latent common shock, two independent or
  incident-confounded nodes will NOT acquire a spurious inferred edge from `fit`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
from typing import Any

import numpy as np


from backend.investigator.temporal_latent import (
    discover_multilag_edges,
    discover_normal_latent_factors,
)


@dataclass(frozen=True)
class TopologyHypothesis:
    declared_edges: tuple[tuple[int, int], ...]
    selected_edges: tuple[tuple[int, int], ...]
    added_edges: tuple[tuple[int, int], ...]
    weak_declared_edges: tuple[tuple[int, int], ...]
    reoriented_edges: tuple[tuple[int, int], ...]
    ambiguous_edges: tuple[tuple[int, int], ...]
    edge_confidence: dict[tuple[int, int], float]
    graph_hypothesis: str  # "declared" | "augmented" | "reoriented" | "augmented_and_reoriented"
    # Genesis XV: CPDAG & competing-graph uncertainty provenance (backward-compatible defaults)
    cpdag_directed: tuple[tuple[int, int], ...] = ()
    cpdag_undirected: tuple[tuple[int, int], ...] = ()
    lagged_edges: tuple[tuple[int, int], ...] = ()
    contemporaneous_edges: tuple[tuple[int, int], ...] = ()
    competing_graphs: tuple[tuple[tuple[int, int], ...], ...] = ()
    feedback_pairs: tuple[tuple[int, int], ...] = ()
    normal_confounded_pairs: tuple[tuple[int, int, float], ...] = ()
    normal_latent_eigen_excess: float = 0.0
    declared_orientation_prior: float = 0.5
    orientation_used_obs: bool = False
    orientation_split_used: bool = False
    edge_score_note: str = "heuristic_bic_and_fisher_z_not_calibrated_posterior"
    # Genesis XVI: Adaptive multi-lag temporal & normal-history latent factor provenance
    selected_lag_order: int = 0
    edge_lags: dict[tuple[int, int], tuple[int, ...]] | None = None
    nonlinear_lagged_edges: tuple[tuple[int, int], ...] = ()
    latent_factor_groups: tuple[dict[str, Any], ...] = ()
    bidirected_edges: tuple[tuple[int, int], ...] = ()
    global_n_factors_bic: int = 0

    def to_summary(self) -> dict[str, Any]:
        return {
            "graph_hypothesis": self.graph_hypothesis,
            "declared_edge_count": len(self.declared_edges),
            "selected_edge_count": len(self.selected_edges),
            "added_edges": [list(e) for e in self.added_edges],
            "weak_declared_edges": [list(e) for e in self.weak_declared_edges],
            "reoriented_edges": [list(e) for e in self.reoriented_edges],
            "ambiguous_edges": [list(e) for e in self.ambiguous_edges],
            "edge_confidence": {f"{u}->{v}": round(c, 4) for (u, v), c in sorted(self.edge_confidence.items())},
            "cpdag_directed": [list(e) for e in self.cpdag_directed],
            "cpdag_undirected": [list(e) for e in self.cpdag_undirected],
            "lagged_edges": [list(e) for e in self.lagged_edges],
            "contemporaneous_edges": [list(e) for e in self.contemporaneous_edges],
            "competing_graph_count": len(self.competing_graphs),
            "competing_graphs": [[list(e) for e in g] for g in self.competing_graphs],
            "feedback_pairs": [list(e) for e in self.feedback_pairs],
            "normal_confounded_pairs": [{"a": a, "b": b, "resid_corr": round(r, 4)} for a, b, r in self.normal_confounded_pairs],
            "normal_latent_eigen_excess": round(self.normal_latent_eigen_excess, 4),
            "declared_orientation_prior": round(self.declared_orientation_prior, 4),
            "orientation_used_obs": self.orientation_used_obs,
            "orientation_split_used": self.orientation_split_used,
            "edge_score_note": self.edge_score_note,
            "selected_lag_order": self.selected_lag_order,
            "edge_lags": {f"{u}->{v}": list(ls) for (u, v), ls in sorted((self.edge_lags or {}).items())},
            "nonlinear_lagged_edges": [list(e) for e in self.nonlinear_lagged_edges],
            "latent_factor_groups": list(self.latent_factor_groups),
            "bidirected_edges": [list(e) for e in self.bidirected_edges],
            "global_n_factors_bic": self.global_n_factors_bic,
        }


def _is_acyclic(d: int, edges: set[tuple[int, int]]) -> bool:
    parents: dict[int, set[int]] = {i: set() for i in range(d)}
    for u, v in edges:
        if u == v:
            return False
        parents[v].add(u)
    try:
        list(TopologicalSorter(parents).static_order())
        return True
    except CycleError:
        return False


def _bic_gauss(X: np.ndarray, y: np.ndarray) -> float:
    n, p = X.shape
    reg = np.eye(p, dtype=float) * 0.1
    reg[0, 0] = 0.0
    beta = np.linalg.solve(X.T @ X + reg, X.T @ y)
    e = y - X @ beta
    return n * math.log(max(float(np.dot(e, e)), 1e-12) / n) + p * math.log(max(n, 2))


def _t_student_bic(X: np.ndarray, y: np.ndarray) -> float:
    n, p = X.shape
    reg = np.eye(p, dtype=float) * 0.1
    reg[0, 0] = 0.0
    w = np.ones(n, dtype=float)
    e = y
    for _ in range(3):
        Xw = X.T * w
        beta = np.linalg.solve(Xw @ X + reg, Xw @ y)
        e = y - X @ beta
        mad = max(float(np.median(np.abs(e - np.median(e)))) * 1.4826, 1e-4)
        ae = np.abs(e)
        w = np.where(ae <= 2.2 * mad, 1.0, (2.2 * mad) / np.maximum(ae, 1e-8))
    s = max(float(np.median(np.abs(e - np.median(e)))) * 1.4826, 0.03)
    ll = -0.5 * 5.0 * float(np.sum(np.log1p((e * e) / (4.0 * s * s)))) - n * math.log(s)
    return -2.0 * ll + p * math.log(max(n, 2))


def _fast_med_mad_t(x: np.ndarray) -> tuple[float, float]:
    n = x.shape[0]
    if n == 0:
        return 0.0, 0.0
    h = n >> 1
    p = np.partition(x, h)
    med = float(p[h]) if (n & 1) else 0.5 * (float(p[h - 1]) + float(p[h]))
    ad = np.abs(x - med)
    p2 = np.partition(ad, h)
    mad = float(p2[h]) if (n & 1) else 0.5 * (float(p2[h - 1]) + float(p2[h]))
    return med, mad * 1.4826


def _pcorr(R: np.ndarray, i: int, j: int, cond: tuple[int, ...]) -> float:
    k = len(cond)
    if k == 0:
        return float(R[i, j])
    if k == 1:
        c = cond[0]
        ric, rjc = float(R[i, c]), float(R[j, c])
        den = (1.0 - ric * ric) * (1.0 - rjc * rjc)
        return float((R[i, j] - ric * rjc) / math.sqrt(den)) if den > 1e-12 else 0.0
    if k == 2:
        c0, c1 = cond[0], cond[1]
        a, b, r = float(R[i, j]), float(R[i, c0]), float(R[i, c1])
        d_ = float(R[j, c0]); e = float(R[j, c1]); f = float(R[c0, c1])
        # First partial out c0, then c1 (closed-form 2-step recursion, zero np.linalg.inv!).
        den0_i = 1.0 - b * b; den0_j = 1.0 - d_ * d_; den0_c = 1.0 - f * f
        if den0_i <= 1e-12 or den0_j <= 1e-12 or den0_c <= 1e-12:
            return 0.0
        rij_0 = (a - b * d_) / math.sqrt(den0_i * den0_j)
        ric_0 = (r - b * f) / math.sqrt(den0_i * den0_c)
        rjc_0 = (e - d_ * f) / math.sqrt(den0_j * den0_c)
        den1 = (1.0 - ric_0 * ric_0) * (1.0 - rjc_0 * rjc_0)
        return float((rij_0 - ric_0 * rjc_0) / math.sqrt(den1)) if den1 > 1e-12 else 0.0
    idx = [i, j, *cond]
    sub = R[np.ix_(idx, idx)]
    try:
        P = np.linalg.inv(sub + np.eye(len(idx), dtype=float) * 1e-6)
        return float(-P[0, 1] / math.sqrt(max(P[0, 0] * P[1, 1], 1e-12)))
    except np.linalg.LinAlgError:
        return 0.0


def _fisher_z(r: float, n_eff: int, k: int) -> float:
    rc = max(-0.99999, min(0.99999, r))
    return 0.5 * math.log((1.0 + rc) / (1.0 - rc)) * math.sqrt(max(n_eff - k - 3, 4))


def _sparse_shift_nll(zs: list[float], *, pi: float = 0.25, slab_scale: float = 2.0) -> float:
    """Spike-and-slab marginal NLL with a heavy-tailed Cauchy slab for sparse mechanism shifts."""
    log_p0 = math.log(1.0 - pi) - 0.5 * math.log(2.0 * math.pi)
    log_p1 = math.log(pi) - math.log(math.pi * slab_scale)
    total = 0.0
    for z in zs:
        z2 = z * z
        lp0 = log_p0 - 0.5 * z2
        lp1 = log_p1 - math.log1p(z2 / (slab_scale * slab_scale))
        hi = lp0 if lp0 >= lp1 else lp1
        total -= hi + math.log(math.exp(lp0 - hi) + math.exp(lp1 - hi))
    return total


def _node_lag_t_stat(zw: np.ndarray, u: int, v: int) -> tuple[float, float]:
    """Test u_{t-1} -> v_t conditioned on v_{t-1} and contemporaneous u_t (kills AR(1) bleed)."""
    n = zw.shape[0]
    X = np.column_stack([np.ones(n - 1, dtype=float), zw[:-1, v], zw[1:, u], zw[:-1, u]])
    G = X.T @ X + np.diag([0.0, 0.5, 0.5, 0.5])
    beta = np.linalg.solve(G, X.T @ zw[1:, v])
    e = zw[1:, v] - X @ beta
    se2 = float(np.dot(e, e)) / max(n - 5, 1)
    inv_33 = float(np.linalg.inv(G)[3, 3])
    t_stat = abs(float(beta[3])) / math.sqrt(max(se2 * inv_33, 1e-12))
    return float(beta[3]), t_stat


def _analyze_normal_history(
    fit: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, set[tuple[int, int]], set[tuple[int, int]], float]:
    """Extract robust scale, VAR(1) whitened residuals, Spearman/Pearson R, lag-1 & feedback edges."""
    n, d = fit.shape
    med = np.median(fit, axis=0)
    mad = np.median(np.abs(fit - med), axis=0) * 1.4826
    sd = np.std(fit, axis=0)
    scale = np.maximum(np.where(mad > 1e-6, np.minimum(sd, 1.4 * mad), sd), 1e-6)
    z = (fit - med) / scale
    zw = np.clip(z, -4.5, 4.5)

    A = zw[:-1]
    B = zw[1:]
    G = A.T @ A + np.eye(d, dtype=float) * 2.0
    var1 = np.linalg.solve(G, A.T @ B)
    auto_max = float(np.max(np.abs(np.diag(var1)))) if d > 0 else 0.0
    E_var = B - A @ var1
    data_use = E_var if auto_max >= 0.25 else zw

    R_p = np.nan_to_num(np.corrcoef(data_use, rowvar=False), nan=0.0)
    np.fill_diagonal(R_p, 1.0)
    ranks = np.empty_like(data_use)
    for j in range(d):
        order = np.argsort(data_use[:, j], kind="mergesort")
        rk = np.empty(len(data_use), dtype=float)
        rk[order] = np.arange(len(data_use), dtype=float)
        ranks[:, j] = rk
    R_s = np.nan_to_num(np.corrcoef(ranks, rowvar=False), nan=0.0)
    np.fill_diagonal(R_s, 1.0)
    # Prefer Spearman over Pearson only when signs agree and rank correlation is stronger (monotonic NL).
    R = np.where((R_p * R_s >= 0.0) & (np.abs(R_s) > np.abs(R_p)), R_s, R_p)
    np.fill_diagonal(R, 1.0)

    lag_edges: set[tuple[int, int]] = set()
    feedback_pairs: set[tuple[int, int]] = set()
    return med, scale, z, zw, data_use, R, lag_edges, feedback_pairs, auto_max


def _detect_normal_latent_excess(
    R: np.ndarray,
    data_use: np.ndarray,
    adj: list[set[int]],
    selected: set[tuple[int, int]],
) -> tuple[tuple[tuple[int, int, float], ...], float]:
    """Screen normal-history residuals for unexplained shared latent factors via MP eigenvalue excess."""
    n_obs, d = data_use.shape
    if d < 3 or n_obs < 32:
        return (), 0.0
    # Compute nodewise DAG residual correlation matrix to separate tree/chain correlation from latent shocks.
    res = np.empty_like(data_use)
    pa_map: dict[int, list[int]] = {j: [] for j in range(d)}
    for u, v in selected:
        pa_map[v].append(u)
    for j in range(d):
        ps = pa_map[j]
        if not ps:
            res[:, j] = data_use[:, j] - float(np.mean(data_use[:, j]))
            continue
        X = np.column_stack([np.ones(n_obs, dtype=float), data_use[:, ps]])
        reg = np.eye(X.shape[1], dtype=float) * 0.1
        reg[0, 0] = 0.0
        b = np.linalg.solve(X.T @ X + reg, X.T @ data_use[:, j])
        res[:, j] = data_use[:, j] - X @ b
    R_res = np.nan_to_num(np.corrcoef(res, rowvar=False), nan=0.0)
    np.fill_diagonal(R_res, 1.0)
    eigs = np.linalg.eigvalsh(R_res)
    mp_edge = (1.0 + math.sqrt(d / max(n_obs, 1))) ** 2
    eig_excess = max(0.0, float(eigs[-1]) - mp_edge)
    # Non-adjacent pairs with strong unexplained normal-history residual correlation.
    pairs: list[tuple[int, int, float]] = []
    n_pairs = max(1, d * (d - 1) // 2)
    z_thr = max(3.5, math.sqrt(2.0 * math.log(n_pairs / 0.02)))
    for i in range(d):
        for j in range(i + 1, d):
            if j in adj[i]:
                continue
            r_ij = float(R_res[i, j])
            if abs(_fisher_z(r_ij, n_obs, 0)) >= z_thr and abs(r_ij) >= 0.25:
                pairs.append((i, j, round(r_ij, 4)))
    return tuple(pairs), float(eig_excess)


def _pc_stable_cpdag(
    zw: np.ndarray,
    R: np.ndarray,
    n_eff: int,
    lag_edges: set[tuple[int, int]],
    feedback_pairs: set[tuple[int, int]],
    decl_set: set[tuple[int, int]],
    *,
    alpha_z: float = 3.0,
    max_k: int = 3,
) -> tuple[list[set[int]], set[tuple[int, int]], set[tuple[int, int]], float, dict[tuple[int, int], float]]:
    """Order-independent PC-stable skeleton + exact BIC-collider v-structures + Meek R1-R3."""
    d = R.shape[0]
    adj: list[set[int]] = [set(j for j in range(d) if j != i) for i in range(d)]
    sepset: dict[tuple[int, int], set[int]] = {}
    pair_strength: dict[tuple[int, int], float] = {}
    # Precompute two-half correlation matrices ONCE (avoids recomputing inside loop!).
    half_n = len(zw) // 2
    R_h1: np.ndarray | None = None
    R_h2: np.ndarray | None = None

    # Cap max_k adaptively for larger graphs so runtime stays strictly bounded.
    eff_max_k = max_k if d <= 20 else 2
    max_nbrs = 6 if d <= 20 else 5

    # Fast check for heavy tails on zw once: use OLS BIC for Gaussian declared edges!
    col_kurt = np.mean(zw ** 4, axis=0)
    is_heavy = bool(np.max(col_kurt) >= 5.0)
    bic_fn = _t_student_bic if is_heavy else _bic_gauss

    for k in range(eff_max_k + 1):
        snap = [sorted(s) for s in adj]
        to_remove: list[tuple[int, int, tuple[int, ...]]] = []
        for i in range(d):
            for j in snap[i]:
                if i >= j:
                    continue
                if (i, j) in lag_edges or (j, i) in lag_edges or (i, j) in feedback_pairs:
                    continue
                is_decl = (i, j) in decl_set or (j, i) in decl_set
                ni = [u for u in snap[i] if u != j]
                nj = [u for u in snap[j] if u != i]
                found: tuple[int, ...] | None = None
                for nbrs in (ni, nj):
                    if len(nbrs) < k:
                        continue
                    if len(nbrs) > max_nbrs:
                        nbrs = sorted(nbrs, key=lambda u: -max(abs(R[i, u]), abs(R[j, u])))[:max_nbrs]
                    for cond in combinations(nbrs, k):
                        fz = _fisher_z(_pcorr(R, i, j, cond), n_eff, k)
                        thr = 2.0 if is_decl else alpha_z
                        if abs(fz) <= thr:
                            # Genesis XVII collider-parent faithfulness guard: a declared common child w
                            # ((i, w) and (j, w) both declared) cannot prune a strongly marginally correlated
                            # declared edge (i, j) via almost-unfaithful cancellation!
                            if is_decl and abs(float(R[i, j])) >= 0.30 and any(
                                (i, c) in decl_set and (j, c) in decl_set for c in cond
                            ):
                                continue
                            if is_decl:
                                # Protect declared edges from false pruning: compare 1-df/2-df
                                # Student-t BIC gains individually (avoids +3*log(n) penalty) and
                                # require weak support in both halves of normal history.
                                cl = list(cond)
                                cols_base = [np.ones(len(zw), dtype=float)] + [zw[:, c] for c in cl]
                                X_base = np.column_stack(cols_base)
                                zi, zj = zw[:, i], zw[:, j]
                                b_j = bic_fn(X_base, zj)
                                b_i = bic_fn(X_base, zi)
                                best_gain = -1e9
                                for z_src, z_tgt, b_tgt in ((zi, zj, b_j), (zj, zi, b_i)):
                                    for basis_cols in (
                                        (z_src,),
                                        (2.0 * z_src / (1.0 + np.abs(z_src)),),
                                        (z_src, np.maximum(z_src, 0.0)),
                                    ):
                                        g = b_tgt - bic_fn(np.column_stack([*cols_base, *basis_cols]), z_tgt)
                                        if g > best_gain:
                                            best_gain = g
                                # Also check lag-1 declared relationship (z_src[t-1] -> z_tgt[t]).
                                if len(zw) >= 24:
                                    cb_lag = [np.ones(len(zw) - 1, dtype=float)] + [zw[1:, c] for c in cl]
                                    Xb_l = np.column_stack(cb_lag)
                                    for s_id, t_id in ((i, j), (j, i)):
                                        if (s_id, t_id) in decl_set:
                                            gl = bic_fn(Xb_l, zw[1:, t_id]) - bic_fn(
                                                np.column_stack([*cb_lag, zw[:-1, s_id]]), zw[1:, t_id],
                                            )
                                            if gl > best_gain:
                                                best_gain = gl
                                if best_gain > -0.5:
                                    continue
                            found = cond
                            break
                    if found is not None:
                        break
                if found is not None:
                    to_remove.append((i, j, found))
        for i, j, found in to_remove:
            adj[i].discard(j)
            adj[j].discard(i)
            sepset[(i, j)] = set(found)
            sepset[(j, i)] = set(found)

    # Record skeleton association strength (heuristic score, NOT calibrated posterior probability).
    for i in range(d):
        for j in adj[i]:
            if i < j:
                r_ij = abs(float(R[i, j]))
                fz_ij = abs(_fisher_z(r_ij, n_eff, 0))
                pair_strength[(i, j)] = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, fz_ij - 2.5))))

    def _v_bic_adv(u: int, v: int, w: int) -> float:
        ones = np.ones(len(zw), dtype=float)
        bu = _bic_gauss(ones[:, None], zw[:, u])
        bv = _bic_gauss(ones[:, None], zw[:, v])
        bw = _bic_gauss(ones[:, None], zw[:, w])
        bw_u = _bic_gauss(np.column_stack([ones, zw[:, u]]), zw[:, w])
        bw_v = _bic_gauss(np.column_stack([ones, zw[:, v]]), zw[:, w])
        bu_w = _bic_gauss(np.column_stack([ones, zw[:, w]]), zw[:, u])
        bv_w = _bic_gauss(np.column_stack([ones, zw[:, w]]), zw[:, v])
        bw_uv = _bic_gauss(np.column_stack([ones, zw[:, u], zw[:, v]]), zw[:, w])
        return min(bu + bw_u + bv_w, bv + bw_v + bu_w, bw + bu_w + bv_w) - (bu + bv + bw_uv)

    directed: set[tuple[int, int]] = set()
    for u, v in sorted(lag_edges):
        if _is_acyclic(d, directed | {(u, v)}):
            directed.add((u, v))
            adj[u].add(v)
            adj[v].add(u)

    # Unshielded v-structures with exact BIC + conditional partial-correlation guards.
    v_cands: list[tuple[float, int, int, int]] = []
    for w in range(d):
        nbrs = sorted(adj[w])
        for ai in range(len(nbrs)):
            u = nbrs[ai]
            for bi in range(ai + 1, len(nbrs)):
                v = nbrs[bi]
                if v in adj[u]:
                    continue
                sep = sepset.get((u, v), set())
                if w in sep:
                    continue
                r0 = abs(_pcorr(R, u, v, tuple(sorted(sep))))
                r1 = abs(_pcorr(R, u, v, tuple(sorted(sep | {w}))))
                fz0 = abs(_fisher_z(r0, n_eff, len(sep)))
                fz1 = abs(_fisher_z(r1, n_eff, len(sep) + 1))
                adv = _v_bic_adv(u, v, w)
                decl_agrees = (u, w) in decl_set and (v, w) in decl_set
                decl_contra = (w, u) in decl_set or (w, v) in decl_set
                if decl_agrees and (adv > -2.0 or fz1 >= 2.2):
                    v_cands.append((adv + 10.0, u, v, w))
                elif (not decl_contra) and adv > 3.0 and (r1 - r0 >= 0.08 or fz1 - fz0 >= 1.8):
                    v_cands.append((adv, u, v, w))
                elif decl_contra and adv > 16.0 and fz0 <= 1.2 and fz1 >= 4.5 and (r1 - r0 >= 0.22):
                    # Verify collider jump replicates in both halves of fit (cached once).
                    if R_h1 is None or R_h2 is None:
                        R_h1 = np.nan_to_num(np.corrcoef(zw[:half_n], rowvar=False), nan=0.0)
                        R_h2 = np.nan_to_num(np.corrcoef(zw[half_n:], rowvar=False), nan=0.0)
                    r1_h1 = abs(_pcorr(R_h1, u, v, tuple(sorted(sep | {w}))))
                    r1_h2 = abs(_pcorr(R_h2, u, v, tuple(sorted(sep | {w}))))
                    if r1_h1 >= 0.18 and r1_h2 >= 0.18:
                        v_cands.append((adv, u, v, w))
    v_cands.sort(reverse=True)
    for _adv, u, v, w in v_cands:
        if (w, u) in directed or (w, v) in directed:
            continue
        if _is_acyclic(d, directed | {(u, w), (v, w)}):
            directed.add((u, w))
            directed.add((v, w))

    # Meek rules R1-R3 (acyclicity-safe propagation).
    def _undir(x: int, y: int) -> bool:
        return y in adj[x] and (x, y) not in directed and (y, x) not in directed

    changed = True
    while changed:
        changed = False
        for u, v in list(directed):
            for w in list(adj[v]):
                if w != u and _undir(v, w) and w not in adj[u] and _is_acyclic(d, directed | {(v, w)}):
                    directed.add((v, w))
                    changed = True
        for u, v in list(directed):
            for w in list(adj[u]):
                if _undir(u, w) and (v, w) in directed and _is_acyclic(d, directed | {(u, w)}):
                    directed.add((u, w))
                    changed = True
        for u in range(d):
            for w in list(adj[u]):
                if not _undir(u, w):
                    continue
                cands = [x for x in adj[u] if x != w and _undir(u, x) and (x, w) in directed]
                if any(cands[i2] not in adj[cands[i1]] for i1 in range(len(cands)) for i2 in range(i1 + 1, len(cands))):
                    if _is_acyclic(d, directed | {(u, w)}):
                        directed.add((u, w))
                        changed = True

    undir = {
        (i, j)
        for i in range(d)
        for j in adj[i]
        if i < j and (i, j) not in directed and (j, i) not in directed and (i, j) not in feedback_pairs
    }

    # Empirical-Bayes (Beta-Binomial) trust in declared orientation from agreed vs contradicted edges ONLY.
    n_contra = sum(1 for u, v in directed if (v, u) in decl_set)
    n_agree = sum(1 for u, v in directed if (u, v) in decl_set)
    if n_contra > 0:
        pi_decl = (n_agree + 0.5) / (n_agree + 2.0 * n_contra + 1.0)
    elif not decl_set:
        pi_decl = 0.5
    else:
        pi_decl = (n_agree + 3.0) / (n_agree + 3.5)

    return adj, directed, undir, float(pi_decl), pair_strength


def _node_shift_z(fit_z: np.ndarray, obs_z: np.ndarray, v: int, pa_list: list[int], use_lag: bool) -> float:
    if use_lag:
        yf = fit_z[1:, v]
        yo = obs_z[1:, v]
        cf = [np.ones(len(yf), dtype=float), fit_z[:-1, v]]
        co = [np.ones(len(yo), dtype=float), obs_z[:-1, v]]
        for p in pa_list:
            cf.extend((fit_z[1:, p], fit_z[:-1, p]))
            co.extend((obs_z[1:, p], obs_z[:-1, p]))
    else:
        yf = fit_z[:, v]
        yo = obs_z[:, v]
        cf = [np.ones(len(yf), dtype=float)] + [fit_z[:, p] for p in pa_list]
        co = [np.ones(len(yo), dtype=float)] + [obs_z[:, p] for p in pa_list]
    Xf = np.column_stack(cf)
    Xo = np.column_stack(co)
    reg = np.eye(Xf.shape[1], dtype=float) * 0.1
    reg[0, 0] = 0.0
    beta = np.linalg.solve(Xf.T @ Xf + reg, Xf.T @ yf)
    ef = yf - Xf @ beta
    eo = yo - Xo @ beta
    _, mad_ef = _fast_med_mad_t(ef)
    sc = max(mad_ef, 0.05)
    r = eo / sc
    dl, _ = _fast_med_mad_t(r)
    for _ in range(4):
        w = 5.0 / (4.0 + (r - dl) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        dl = float(np.sum(w * r) / den)
    return abs(dl) * math.sqrt((5.0 / 7.0) * len(r))


def _initial_acyclic_extension(
    d: int,
    directed: set[tuple[int, int]],
    u_list: list[tuple[int, int]],
    decl_set: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    edges = set(directed)
    for a, b in u_list:
        if (b, a) in decl_set and _is_acyclic(d, edges | {(b, a)}):
            edges.add((b, a))
        elif (a, b) in decl_set and _is_acyclic(d, edges | {(a, b)}):
            edges.add((a, b))
        elif _is_acyclic(d, edges | {(a, b)}):
            edges.add((a, b))
        elif _is_acyclic(d, edges | {(b, a)}):
            edges.add((b, a))
    return edges


def _orient_cpdag_and_enumerate(
    d: int,
    fit_z: np.ndarray,
    obs_z: np.ndarray | None,
    directed: set[tuple[int, int]],
    undir: set[tuple[int, int]],
    decl_set: set[tuple[int, int]],
    *,
    auto_max: float,
    pi_decl: float,
    max_competing_graphs: int = 8,
) -> tuple[set[tuple[int, int]], list[tuple[tuple[int, int], ...]], list[tuple[int, int]], bool]:
    u_list = sorted(undir)
    base_edges = _initial_acyclic_extension(d, directed, u_list, decl_set)
    competing: list[tuple[tuple[int, int], ...]] = [tuple(sorted(base_edges))]
    if not u_list:
        return base_edges, competing, [], False
    if obs_z is None or obs_z.shape[0] < 4:
        return base_edges, competing, list(u_list), False

    use_lag = auto_max >= 0.25
    prior_odds = max(0.0, min(2.4, math.log(max(pi_decl, 1e-4) / max(1.0 - pi_decl, 1e-4))))
    edges = set(base_edges)
    pa: dict[int, list[int]] = {j: [u for u, v in edges if v == j] for j in range(d)}
    _z_cache: dict[tuple[int, tuple[int, ...]], float] = {}

    def _zs_cached(node: int, pa_l: list[int]) -> float:
        key = (node, tuple(sorted(pa_l)))
        val = _z_cache.get(key)
        if val is None:
            val = _node_shift_z(fit_z, obs_z, node, pa_l, use_lag)
            _z_cache[key] = val
        return val

    zs = [_zs_cached(j, pa[j]) for j in range(d)]

    for _ in range(3):
        moved = False
        for a, b in u_list:
            if (a, b) in edges:
                cur, rev = (a, b), (b, a)
            elif (b, a) in edges:
                cur, rev = (b, a), (a, b)
            else:
                continue
            cand = (edges - {cur}) | {rev}
            if not _is_acyclic(d, cand):
                continue
            u, v = cur
            pa_u_n = [*pa[u], v]
            pa_v_n = [p for p in pa[v] if p != u]
            zu_n = _zs_cached(u, pa_u_n)
            zv_n = _zs_cached(v, pa_v_n)
            old_c = _sparse_shift_nll([zs[u], zs[v]])
            new_c = _sparse_shift_nll([zu_n, zv_n])
            margin = prior_odds if cur in decl_set else (-prior_odds if rev in decl_set else 0.5)
            if new_c + margin < old_c:
                edges = cand
                pa[u], pa[v] = pa_u_n, pa_v_n
                zs[u], zs[v] = zu_n, zv_n
                moved = True
        if not moved:
            break

    sel_tup = tuple(sorted(edges))
    if sel_tup not in competing:
        competing.insert(0, sel_tup)

    # Identify genuinely ambiguous undirected edges & enumerate Markov-equivalent alternatives.
    ambiguous: list[tuple[int, int]] = []
    for a, b in u_list:
        if (a, b) in edges:
            cur, rev = (a, b), (b, a)
        elif (b, a) in edges:
            cur, rev = (b, a), (a, b)
        else:
            continue
        cand = (edges - {cur}) | {rev}
        if not _is_acyclic(d, cand):
            continue
        u, v = cur
        pa_u_n = [*pa[u], v]
        pa_v_n = [p for p in pa[v] if p != u]
        zu_n = _node_shift_z(fit_z, obs_z, u, pa_u_n, use_lag)
        zv_n = _node_shift_z(fit_z, obs_z, v, pa_v_n, use_lag)
        delta = abs(_sparse_shift_nll([zu_n, zv_n]) - _sparse_shift_nll([zs[u], zs[v]]))
        if delta < 1.5:
            ambiguous.append((a, b))
            if len(competing) < max_competing_graphs:
                ct = tuple(sorted(cand))
                if ct not in competing:
                    competing.append(ct)

    return edges, competing, ambiguous, True


def infer_topology_hypotheses(
    fit: np.ndarray,
    observed: np.ndarray | None,
    declared_edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    alpha_z: float = 3.0,
    max_k: int = 3,
    max_lag: int = 6,
    timestamps: np.ndarray | None = None,
    allow_reorient_weak: bool = True,
    orientation_split: bool = False,
    max_competing_graphs: int = 8,
) -> TopologyHypothesis:
    """Infer CPDAG, adaptive multi-lag edges, latent factors, competing DAGs, and selected DAG.

    Zero incident labels are ever accepted. Combines:
    - Adaptive-order VAR(p) + PCMCI-style conditioned multi-lag discovery (`max_lag`).
    - PC-stable contemporaneous skeleton + two-half BIC collider v-structures + Meek R1-R3.
    - EM factor-analysis + tetrad/spectral normal-history latent confounder discovery.
    - Optional incident-window Cauchy-slab Markov-equivalence breaking (`orientation_split`).
    """
    n, d = fit.shape
    declared = set(declared_edges)
    if n < 32 or d < 2:
        de = tuple(sorted(declared))
        return TopologyHypothesis(
            de, de, (), (), (), (), {e: 0.5 for e in de}, "declared",
            competing_graphs=(de,), contemporaneous_edges=de,
        )

    _med, scale, fit_z, zw, data_use_v1, R_v1, _lag_v1, _fb_v1, auto_max = _analyze_normal_history(fit)
    # Genesis XVI: Adaptive multi-lag temporal causal discovery (fast early-exit on i.i.d. graphs;
    # nonlinear sq/abs scan opt-in via discover_multilag_edges(check_nonlinear=True) to prevent AR echoes).
    ml = discover_multilag_edges(fit, max_lag=max_lag, timestamps=timestamps, check_nonlinear=False)
    lag_edges = set(ml.lagged_edges)
    feedback_pairs = set(ml.feedback_pairs)
    auto_eff = max(auto_max, ml.auto_max)
    if ml.selected_lag_order >= 1 and ml.whitened_residuals.shape[0] >= 32:
        data_use = ml.whitened_residuals
        R_p = np.nan_to_num(np.corrcoef(data_use, rowvar=False), nan=0.0)
        np.fill_diagonal(R_p, 1.0)
        ranks = np.empty_like(data_use)
        for j in range(d):
            order = np.argsort(data_use[:, j], kind="mergesort")
            rk = np.empty(len(data_use), dtype=float)
            rk[order] = np.arange(len(data_use), dtype=float)
            ranks[:, j] = rk
        R_s = np.nan_to_num(np.corrcoef(ranks, rowvar=False), nan=0.0)
        np.fill_diagonal(R_s, 1.0)
        R = np.where((R_p * R_s >= 0.0) & (np.abs(R_s) > np.abs(R_p)), R_s, R_p)
        np.fill_diagonal(R, 1.0)
    else:
        data_use = data_use_v1
        R = R_v1

    adj, directed, undir, pi_decl, pair_strength = _pc_stable_cpdag(
        zw, R, len(data_use), lag_edges, feedback_pairs, declared, alpha_z=alpha_z, max_k=max_k,
    )

    obs_use: np.ndarray | None = None
    split_used = False
    if allow_reorient_weak and observed is not None and observed.shape[1] == d:
        obs_z_full = (observed - _med) / scale
        if orientation_split and obs_z_full.shape[0] >= 8:
            obs_use = obs_z_full[: obs_z_full.shape[0] // 2]
            split_used = True
        else:
            obs_use = obs_z_full

    selected, competing, ambiguous, used_obs = _orient_cpdag_and_enumerate(
        d, fit_z, obs_use, directed, undir, declared,
        auto_max=auto_eff, pi_decl=pi_decl, max_competing_graphs=max_competing_graphs,
    )

    # Genesis XVI: Joint clique EM factor + vanishing tetrad + MP residual latent discovery!
    lat_res = discover_normal_latent_factors(data_use, adj, selected)
    norm_pairs = lat_res.normal_confounded_pairs
    norm_excess = lat_res.normal_latent_eigen_excess

    added = tuple(sorted(e for e in selected if e not in declared and (e[1], e[0]) not in declared))
    reoriented = tuple(sorted(e for e in selected if (e[1], e[0]) in declared))
    weak_decl = tuple(sorted(e for e in declared if e not in selected and (e[1], e[0]) not in selected))
    contemp = tuple(sorted(e for e in selected if e not in lag_edges))

    conf: dict[tuple[int, int], float] = {}
    for u, v in sorted(selected):
        key = (min(u, v), max(u, v))
        base = pair_strength.get(key, 0.5)
        if key in lat_res.bidirected_edges:
            conf[(u, v)] = min(base, 0.45)  # Honest uncertainty downgrade when clique fits latent factor!
        elif (u, v) in directed:
            conf[(u, v)] = max(base, 0.75)
        elif key in ambiguous:
            conf[(u, v)] = min(base, 0.55)
        else:
            conf[(u, v)] = base

    if added and reoriented:
        hyp = "augmented_and_reoriented"
    elif added:
        hyp = "augmented"
    elif reoriented:
        hyp = "reoriented"
    else:
        hyp = "declared"

    return TopologyHypothesis(
        declared_edges=tuple(sorted(declared)),
        selected_edges=tuple(sorted(selected)),
        added_edges=added,
        weak_declared_edges=weak_decl,
        reoriented_edges=reoriented,
        ambiguous_edges=tuple(sorted(ambiguous)),
        edge_confidence=conf,
        graph_hypothesis=hyp,
        cpdag_directed=tuple(sorted(directed)),
        cpdag_undirected=tuple(sorted(undir)),
        lagged_edges=tuple(sorted(lag_edges & selected)),
        contemporaneous_edges=contemp,
        competing_graphs=tuple(competing),
        feedback_pairs=tuple(sorted(feedback_pairs)),
        normal_confounded_pairs=norm_pairs,
        normal_latent_eigen_excess=norm_excess,
        declared_orientation_prior=pi_decl,
        orientation_used_obs=used_obs,
        orientation_split_used=split_used,
        selected_lag_order=ml.selected_lag_order,
        edge_lags={e: ml.edge_lags[e] for e in sorted(lag_edges & selected) if e in ml.edge_lags},
        nonlinear_lagged_edges=ml.nonlinear_lagged_edges,
        latent_factor_groups=tuple(g.to_dict() for g in lat_res.latent_factor_groups),
        bidirected_edges=lat_res.bidirected_edges,
        global_n_factors_bic=lat_res.global_n_factors_bic,
    )
