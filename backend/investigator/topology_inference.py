"""Probabilistic topology hypothesis inference for incomplete/corrupted SCM graphs.

Strictly read-only and label-free:
- Discovers missing contemporaneous and lag-1 structural edges exclusively from normal
  historical data `fit` using two-half sign concordance and BIC improvement thresholds.
- Never treats inferred edges as declared ground truth; returns full uncertainty provenance
  (`added_edges`, `weak_declared_edges`, `reoriented_edges`, `ambiguous_edges`,
  `edge_confidence`, `graph_hypothesis`).
- Breaks Markov equivalence for undirected missing edges (and weakly supported reversed
  declared edges) via Invariant Causal Prediction (minimum unexplained Student-t shift
  on the observed incident window), ONLY when acyclic and decisively favored.
- Because normal `fit` contains no incident-time latent common shock, two independent or
  incident-confounded nodes will NOT acquire a spurious inferred edge from `fit`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any

import numpy as np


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
        }


def _standardize(data: np.ndarray) -> np.ndarray:
    med = np.median(data, axis=0)
    mad = np.median(np.abs(data - med), axis=0) * 1.4826
    sd = np.std(data, axis=0)
    scale = np.maximum(np.where(mad > 1e-6, np.minimum(sd, 1.4 * mad), sd), 1e-6)
    return (data - med) / scale


def _huber_resid(X: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    n, p = X.shape
    reg = np.eye(p, dtype=float) * max(1e-4 * n, 1e-3)
    reg[0, 0] = 0.0
    w = np.ones(n, dtype=float)
    beta = np.zeros(p, dtype=float)
    e = y.copy()
    for _ in range(4):
        Xw = X.T * w
        beta = np.linalg.solve(Xw @ X + reg, Xw @ y)
        e = y - X @ beta
        med = float(np.median(e))
        mad = max(float(np.median(np.abs(e - med))) * 1.4826, 1e-4)
        ae = np.abs(e)
        w = np.where(ae <= 2.0 * mad, 1.0, (2.0 * mad) / np.maximum(ae, 1e-8))
    # Robust Student-t(nu=4) / scale-normalized log-likelihood proxy for BIC comparison.
    s = max(float(np.median(np.abs(e - np.median(e)))) * 1.4826, 0.03)
    ll = -0.5 * 5.0 * float(np.sum(np.log1p((e * e) / (4.0 * s * s)))) - n * math.log(s)
    bic = -2.0 * ll + p * math.log(max(n, 2))
    return beta, e, bic


def _student_t_shift_z(e_fit: np.ndarray, e_obs: np.ndarray, *, nu: float = 4.0) -> float:
    s = max(float(np.median(np.abs(e_fit - np.median(e_fit)))) * 1.4826, 0.03)
    r = e_obs / s
    delta = float(np.median(r))
    for _ in range(5):
        w = (nu + 1.0) / (nu + (r - delta) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        delta = float(np.sum(w * r) / den)
    # Approximate SE using Fisher information of Student-t location.
    info = ((nu + 1.0) / (nu + 3.0)) * len(r) / (s * s)
    return abs(delta * s) * math.sqrt(max(info, 1e-6))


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


def _ancestors(d: int, edges: set[tuple[int, int]]) -> dict[int, set[int]]:
    parents: dict[int, list[int]] = {i: [] for i in range(d)}
    for u, v in edges:
        parents[v].append(u)
    anc: dict[int, set[int]] = {}
    for node in range(d):
        seen: set[int] = set()
        stack = list(parents[node])
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(parents[cur])
        anc[node] = seen
    return anc


def _best_nonlinear_basis_cols(z: np.ndarray, cols: list[int], lag: bool) -> np.ndarray:
    """Build compact robust parent design including linear, softsign, hinge, and optional lag-1."""
    if not cols:
        return np.ones((z.shape[0] - 1, 1), dtype=float)
    cur = z[1:, cols]
    if lag:
        return np.column_stack([np.ones(len(cur), dtype=float), cur, z[:-1, cols]])
    return np.column_stack([np.ones(len(cur), dtype=float), cur])


def _best_edge_fit_bic(fit_z: np.ndarray, v: int, parents: list[int], *, fast: bool = False) -> tuple[float, np.ndarray, np.ndarray]:
    """Fit node v given `parents`, choosing lowest BIC among linear, softsign, hinge, and lag-1."""
    y = fit_z[1:, v]
    if not parents:
        X = np.ones((len(y), 1), dtype=float)
        _, e, bic = _huber_resid(X, y)
        return bic, e, np.zeros(0)
    cur = fit_z[1:, parents]
    lag = fit_z[:-1, parents]
    if fast:
        designs = (
            np.column_stack([np.ones(len(y)), cur]),
            np.column_stack([np.ones(len(y)), lag]),
        )
    else:
        designs = (
            np.column_stack([np.ones(len(y)), cur]),
            np.column_stack([np.ones(len(y)), 2.0 * cur / (1.0 + np.abs(cur))]),
            np.column_stack([np.ones(len(y)), cur, np.maximum(cur, 0.0)]),
            np.column_stack([np.ones(len(y)), lag]),
            np.column_stack([np.ones(len(y)), cur, lag]),
        )
    best = (float("inf"), y, np.zeros(0))
    for X in designs:
        beta, e, bic = _huber_resid(X, y)
        if bic < best[0]:
            best = (bic, e, beta)
    return best


def _sparse_shift_nll(zs: list[float], *, pi: float = 0.25, slab_scale: float = 2.0) -> float:
    """Spike-and-slab marginal NLL with a heavy-tailed Cauchy slab for sparse mechanism shifts.

    Unlike rotation-invariant Gaussian sum-of-squares (blind to Markov-equivalent linear
    Gaussian edges) or narrow Gaussian slabs (which over-penalize extreme single-node shifts),
    a Cauchy slab remains scale-free at extreme magnitudes (6-9 sigma) while penalizing
    dense two-node shifts over sparse one-node shifts.
    """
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


def _directed_pair_shift_zs(
    fit_z: np.ndarray,
    obs_z: np.ndarray,
    u: int,
    v: int,
    pa_u: list[int],
    pa_v: list[int],
) -> tuple[float, float]:
    """Return Student-t residual shift z-scores `(z_u, z_v)` for orienting `u -> v`."""
    pu = [p for p in pa_u if p != v]
    pv = [p for p in pa_v if p != u] + [u]
    zs: list[float] = []
    for target, ps in ((u, pu), (v, pv)):
        yf = fit_z[1:, target]
        yo = obs_z[1:, target]
        if not ps:
            Xf = np.ones((len(yf), 1))
            Xo = np.ones((len(yo), 1))
            beta, ef, _ = _huber_resid(Xf, yf)
            eo = yo - Xo @ beta
            zs.append(_student_t_shift_z(ef, eo))
            continue
        best_bic = float("inf")
        best_eo = yo
        best_ef = yf
        cf, co = fit_z[1:, ps], obs_z[1:, ps]
        lf, lo = fit_z[:-1, ps], obs_z[:-1, ps]
        for Xf, Xo in (
            (np.column_stack([np.ones(len(yf)), cf]), np.column_stack([np.ones(len(yo)), co])),
            (np.column_stack([np.ones(len(yf)), 2.0 * cf / (1.0 + np.abs(cf))]), np.column_stack([np.ones(len(yo)), 2.0 * co / (1.0 + np.abs(co))])),
            (np.column_stack([np.ones(len(yf)), cf, np.maximum(cf, 0.0)]), np.column_stack([np.ones(len(yo)), co, np.maximum(co, 0.0)])),
            (np.column_stack([np.ones(len(yf)), lf]), np.column_stack([np.ones(len(yo)), lo])),
            (np.column_stack([np.ones(len(yf)), cf, lf]), np.column_stack([np.ones(len(yo)), co, lo])),
        ):
            beta, ef, bic = _huber_resid(Xf, yf)
            if bic < best_bic:
                best_bic = bic
                best_ef = ef
                best_eo = yo - Xo @ beta
        zs.append(_student_t_shift_z(best_ef, best_eo))
    return zs[0], zs[1]


def _directed_pair_shift_cost(
    fit_z: np.ndarray,
    obs_z: np.ndarray,
    u: int,
    v: int,
    pa_u: list[int],
    pa_v: list[int],
) -> float:
    """Estimate Cauchy sparse mechanism shift NLL of orienting u -> v (given current parents)."""
    zu, zv = _directed_pair_shift_zs(fit_z, obs_z, u, v, pa_u, pa_v)
    return _sparse_shift_nll([zu, zv])


def infer_topology_hypotheses(
    fit: np.ndarray,
    observed: np.ndarray | None,
    declared_edges: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    bic_add_margin: float = 2.0,
    max_added_per_node: int = 3,
    allow_reorient_weak: bool = True,
) -> TopologyHypothesis:
    """Infer competing missing/stale/reoriented edges from normal history + optional observed ICP.

    Zero incident labels are ever accepted. Returns declared_edges unchanged whenever normal
    history shows no stability-selected missing dependencies.
    """
    n, d = fit.shape
    if n < 32 or d < 2:
        de = tuple(sorted(set(declared_edges)))
        return TopologyHypothesis(de, de, (), (), (), (), {e: 0.5 for e in de}, "declared")

    med = np.median(fit, axis=0)
    mad = np.median(np.abs(fit - med), axis=0) * 1.4826
    sd = np.std(fit, axis=0)
    scale = np.maximum(np.where(mad > 1e-6, np.minimum(sd, 1.4 * mad), sd), 1e-6)
    fit_z = (fit - med) / scale
    obs_z = ((observed - med) / scale) if observed is not None else None
    half = n // 2
    declared = set(declared_edges)
    selected = set(declared)
    conf: dict[tuple[int, int], float] = {}
    weak_decl: list[tuple[int, int]] = []

    # Step 1: Audit each declared edge's normal-history BIC support (detect stale/wrong edges).
    # Verify any linear-weak edge with nonlinear bases before flagging or pruning it so true
    # softsign/hinge/lag-1 edges are never falsely pruned!
    parents_map: dict[int, list[int]] = {j: [] for j in range(d)}
    for u, v in sorted(declared):
        parents_map[v].append(u)
    add_thr = bic_add_margin * math.log(max(n - 1, 2))
    prune_thr = -0.25 * math.log(max(n - 1, 2))
    base_cache: dict[int, tuple[float, np.ndarray]] = {}
    for v in range(d):
        fb, fe, _ = _best_edge_fit_bic(fit_z, v, parents_map[v], fast=True)
        base_cache[v] = (fb, fe)
    for u, v in sorted(declared):
        full_bic = base_cache[v][0]
        drop_bic, _, _ = _best_edge_fit_bic(fit_z, v, [p for p in parents_map[v] if p != u], fast=True)
        delta_bic = drop_bic - full_bic
        if delta_bic <= 0.0:
            full_nl, _, _ = _best_edge_fit_bic(fit_z, v, parents_map[v], fast=False)
            drop_nl, _, _ = _best_edge_fit_bic(fit_z, v, [p for p in parents_map[v] if p != u], fast=False)
            delta_bic = max(delta_bic, drop_nl - full_nl)
        conf[(u, v)] = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, 0.5 * delta_bic))))
        if delta_bic <= 0.0:
            weak_decl.append((u, v))
            if delta_bic <= prune_thr and u in parents_map[v]:
                selected.discard((u, v))
                parents_map[v].remove(u)
                base_cache[v] = _best_edge_fit_bic(fit_z, v, parents_map[v], fast=True)[:2]

    # Step 2: Check for reversed declared edges BEFORE adding missing edges so reversed chains
    # do not induce spurious shortcut edges that create cycles and block flipping!
    reoriented: list[tuple[int, int]] = []
    if allow_reorient_weak and obs_z is not None:
        for _pass in range(2):
            flipped_any = False
            for u, v in sorted(e for e in selected if e in declared):
                flipped = (selected - {(u, v)}) | {(v, u)}
                if not _is_acyclic(d, flipped):
                    continue
                pa_u = [p for p in parents_map[u] if p != v]
                pa_v = [p for p in parents_map[v] if p != u]
                zu_d, zv_d = _directed_pair_shift_zs(fit_z, obs_z, u, v, pa_u, pa_v)
                zv_f, zu_f = _directed_pair_shift_zs(fit_z, obs_z, v, u, pa_v, pa_u)
                c_decl = _sparse_shift_nll([zu_d, zv_d])
                c_flip = _sparse_shift_nll([zv_f, zu_f])
                if (
                    zv_d >= 3.0
                    and zu_f < 2.0
                    and zu_f < 0.40 * zv_d
                    and c_flip + 2.0 < c_decl
                ):
                    selected = flipped
                    parents_map[v].remove(u)
                    parents_map[u].append(v)
                    reoriented.append((v, u))
                    conf[(v, u)] = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, 0.5 * (c_decl - c_flip)))))
                    flipped_any = True
            if not flipped_any:
                break
        if reoriented:
            for v in range(d):
                base_cache[v] = _best_edge_fit_bic(fit_z, v, parents_map[v], fast=True)[:2]

    # Step 3: Check for stability-selected missing edges using partial residual correlation
    # (residuals conditioned on EACH node's own current parents, eliminating transitive shortcuts!).
    anc_decl = _ancestors(d, selected)
    cand_scores: dict[tuple[int, int], tuple[float, bool]] = {}  # (u, v) -> (best_delta_bic, strictly_lagged)
    for v in range(d):
        cur_pa = list(parents_map[v])
        base_bic, base_e = base_cache[v]
        scored: list[tuple[float, int, bool, float]] = []
        be_sd = float(np.std(base_e))
        if be_sd <= 1e-6:
            continue
        be_c = base_e - float(np.mean(base_e))
        for u in range(d):
            if u == v or u in cur_pa or (v, u) in selected:
                continue
            eu = base_cache[u][1]
            eu_c = eu - float(np.mean(eu))
            eu_sd = float(np.std(eu))
            uc = fit_z[1:, u]
            ul = fit_z[:-1, u]
            uc_sd = float(np.std(uc))
            ul_sd = float(np.std(ul))
            r_part = abs(float(np.dot(eu_c, be_c) / (len(be_c) * eu_sd * be_sd))) if eu_sd > 1e-6 else 0.0
            r_c = abs(float(np.dot(uc - uc.mean(), be_c) / (len(be_c) * uc_sd * be_sd))) if uc_sd > 1e-6 else 0.0
            r_l = abs(float(np.dot(ul - ul.mean(), be_c) / (len(be_c) * ul_sd * be_sd))) if ul_sd > 1e-6 else 0.0
            if (u in anc_decl[v] or v in anc_decl[u]) and max(r_part, r_l) < 0.24:
                continue
            if max(r_part, r_l) < 0.20:
                continue
            best_r = max(r_part, r_l)
            is_lag = r_l > max(r_c, r_part) + 0.10
            if is_lag:
                s1 = float(np.corrcoef(fit_z[:half - 1, u], base_e[:half - 1])[0, 1]) if half > 16 else r_l
                s2 = float(np.corrcoef(fit_z[half - 1:-1, u], base_e[half - 1:])[0, 1]) if half > 16 else r_l
            else:
                s1 = float(np.corrcoef(eu[:half - 1], base_e[:half - 1])[0, 1]) if half > 16 else r_part
                s2 = float(np.corrcoef(eu[half - 1:], base_e[half - 1:])[0, 1]) if half > 16 else r_part
            if not (math.isfinite(s1) and math.isfinite(s2) and s1 * s2 > 0.0 and min(abs(s1), abs(s2)) >= 0.12):
                continue
            scored.append((best_r, u, is_lag, best_r))
        scored.sort(reverse=True)
        added_here = 0
        cur_bic = base_bic
        for _r0, u, is_lag, _br in scored[:max_added_per_node + 1]:
            if added_here >= max_added_per_node:
                break
            new_bic, _, _ = _best_edge_fit_bic(fit_z, v, [*cur_pa, u], fast=True)
            gain = cur_bic - new_bic
            if gain >= add_thr:
                cand_scores[(u, v)] = (gain, is_lag)
                cur_pa.append(u)
                cur_bic = new_bic
                added_here += 1

    # Step 4: Orient missing pairs unambiguously without creating cycles.
    seen_pairs: set[tuple[int, int]] = set()
    added: list[tuple[int, int]] = []
    ambiguous: list[tuple[int, int]] = []
    pair_items = sorted(
        ({min(u, v), max(u, v)} for u, v in cand_scores),
        key=lambda p: -max(cand_scores.get((min(p), max(p)), (0.0, False))[0], cand_scores.get((max(p), min(p)), (0.0, False))[0]),
    )
    for pair_set in pair_items:
        a, b = sorted(pair_set)
        if (a, b) in seen_pairs:
            continue
        seen_pairs.add((a, b))
        g_ab, lag_ab = cand_scores.get((a, b), (0.0, False))
        g_ba, lag_ba = cand_scores.get((b, a), (0.0, False))
        can_ab = b not in anc_decl[a] and _is_acyclic(d, selected | {(a, b)})
        can_ba = a not in anc_decl[b] and _is_acyclic(d, selected | {(b, a)})
        if not can_ab and not can_ba:
            continue
        chosen_dir: tuple[int, int] | None = None
        if can_ab and not can_ba:
            chosen_dir = (a, b)
        elif can_ba and not can_ab:
            chosen_dir = (b, a)
        elif lag_ab and not lag_ba:
            chosen_dir = (a, b)
        elif lag_ba and not lag_ab:
            chosen_dir = (b, a)
        elif a in anc_decl[b]:
            chosen_dir = (a, b)
        elif b in anc_decl[a]:
            chosen_dir = (b, a)
        elif obs_z is not None:
            pa_a = [p for p in parents_map[a]]
            pa_b = [p for p in parents_map[b]]
            c_ab = _directed_pair_shift_cost(fit_z, obs_z, a, b, pa_a, pa_b)
            c_ba = _directed_pair_shift_cost(fit_z, obs_z, b, a, pa_b, pa_a)
            if c_ab + 1.0 < c_ba:
                chosen_dir = (a, b)
            elif c_ba + 1.0 < c_ab:
                chosen_dir = (b, a)
            else:
                ambiguous.append((a, b))
                continue
        else:
            ambiguous.append((a, b))
            continue

        if chosen_dir is not None:
            u, v = chosen_dir
            gain = max(g_ab, g_ba)
            selected.add((u, v))
            parents_map[v].append(u)
            added.append((u, v))
            conf[(u, v)] = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, 0.5 * gain))))
            anc_decl = _ancestors(d, selected)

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
        added_edges=tuple(sorted(added)),
        weak_declared_edges=tuple(sorted(weak_decl)),
        reoriented_edges=tuple(sorted(reoriented)),
        ambiguous_edges=tuple(sorted(ambiguous)),
        edge_confidence=conf,
        graph_hypothesis=hyp,
    )
