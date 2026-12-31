"""Genesis VIII mechanism-level causal localization evaluation (completing G7 design.json).

Fresh random structural causal systems across 6 mechanism families x 32 systems x 6 arms
(null, 2 singles, 3 pairs = 1,152 trials):
- linear_dag: linear Gaussian SCM
- lagged_linear: linear SCM with lag-1 dynamics
- nonlinear_tanh: saturating nonlinear SCM
- heavy_tail_ar: AR(1) autocorrelated heavy-tailed innovations
- latent_confounded: unobserved shared driver affecting 2+ nodes
- dense_diamond: diamond/multi-path DAG with mediation

Compares strictly read-only on identical numerical arrays (zero hidden graph/label input):
- genesis3_mechanism (robust maximum over linear residuals)
- genesis4_causal (nonlinear + prediction-variance sparse localization)
- genesis5_causal (joint covariance forward sparse marginal likelihood)
- g8_scm_beam (new beam-search sparse SCM with residual-covariance latent-driver test)
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import numpy as np

from scripts import genesis3_mechanism as g3
from scripts import genesis4_causal as g4
from scripts import genesis5_causal as g5

CACHE = Path(".venv/g8")
ROOT = Path("docs/engineering/genesis_viii")


def _load_mechanism_seed() -> int:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    expected = design["seed_commitments_sha256"]["mechanism_v1"]
    if hashlib.sha256(seeds["mechanism_v1"].encode("utf-8")).hexdigest() != expected:
        raise ValueError("mechanism_v1 seed commitment mismatch")
    return int(seeds["mechanism_v1"], 16)


def _simulate_system(
    rng: np.random.Generator,
    family: str,
    d: int,
    n_rows: int,
    interventions: tuple[int, ...],
    *,
    latent_pair: tuple[int, int] | None = None,
    graph_edges: list[tuple[int, int]],
) -> np.ndarray:
    parents: list[list[int]] = [[] for _ in range(d)]
    for u, v in graph_edges:
        parents[v].append(u)
    weights = rng.uniform(0.45, 0.90, size=(d, d)) * rng.choice([-1.0, 1.0], size=(d, d))
    phi = 0.55 if family == "heavy_tail_ar" else 0.0
    if family == "heavy_tail_ar":
        noise = rng.standard_t(df=4.0, size=(n_rows, d)) * 0.6
    else:
        noise = rng.normal(0.0, 0.65, size=(n_rows, d))
    if phi:
        for t in range(1, n_rows):
            noise[t] += phi * noise[t - 1]
    if interventions:
        for idx in interventions:
            mag = rng.uniform(2.6, 3.8) * rng.choice([-1.0, 1.0])
            noise[:, idx] += mag
    if latent_pair is not None:
        z = rng.normal(2.8, 0.8, size=n_rows)
        for idx in latent_pair:
            noise[:, idx] += z

    x = np.zeros((n_rows, d), dtype=float)
    for t in range(n_rows):
        for j in range(d):
            val = noise[t, j]
            for p in parents[j]:
                if family == "nonlinear_tanh":
                    val += weights[p, j] * np.tanh(x[t, p])
                elif family == "lagged_linear" and t > 0:
                    val += 0.6 * weights[p, j] * x[t, p] + 0.4 * weights[p, j] * x[t - 1, p]
                else:
                    val += weights[p, j] * x[t, p]
            x[t, j] = np.clip(val, -20.0, 20.0)
    return x


def _g8_beam_localize(fit: np.ndarray, cal: np.ndarray, obs: np.ndarray, edges: list[tuple[int, int]]) -> dict[str, Any]:
    """New beam-search sparse SCM disturbance localizer with exact joint-covariance BIC + latent-driver check."""
    from graphlib import TopologicalSorter
    from math import comb, log

    d = fit.shape[1]
    center = fit.mean(axis=0)
    scale = np.maximum(fit.std(axis=0), 1e-6)
    fit_z = (fit - center) / scale
    cal_z = (cal - center) / scale
    obs_z = (obs - center) / scale

    parents = {i: set() for i in range(d)}
    for u, v in edges:
        parents[v].add(u)
    order = list(TopologicalSorter(parents).static_order())
    # Fit robust ridge+AR(1) equations strictly on `fit_z`.
    models = []
    res_cal = np.zeros((cal_z.shape[0], cal_z.shape[1], d), dtype=float)
    res_obs = np.zeros((obs_z.shape[0], d), dtype=float)
    res_fit_mat = np.zeros((fit_z.shape[0] - 1, d), dtype=float)
    for j in order:
        p = sorted(parents[j])
        if p:
            X = np.column_stack([np.ones(len(fit_z) - 1), fit_z[1:, p], np.tanh(fit_z[1:, p]), fit_z[:-1, p]])
            reg = np.eye(X.shape[1]) * 0.25
            reg[0, 0] = 0.0
            beta = np.linalg.solve(X.T @ X + reg, X.T @ fit_z[1:, j])
            e_fit = fit_z[1:, j] - X @ beta
            # Whitening coefficient AR(1)
            phi = float(np.clip(np.dot(e_fit[:-1], e_fit[1:]) / max(np.dot(e_fit[:-1], e_fit[:-1]), 1e-8), -0.85, 0.85))
            if abs(phi) < 2.0 / np.sqrt(len(e_fit)):
                phi = 0.0
            w_fit = e_fit[1:] - phi * e_fit[:-1]
            sig = max(float(np.median(np.abs(w_fit - np.median(w_fit))) * 1.4826), 0.05)

            def _apply(blk: np.ndarray, p=p, j=j, beta=beta, phi=phi, sig=sig) -> np.ndarray:
                w = blk.shape[0]
                Xb = np.column_stack([np.ones(w - 1), blk[1:, p], np.tanh(blk[1:, p]), blk[:-1, p]])
                eb = blk[1:, j] - Xb @ beta
                wb = eb[1:] - phi * eb[:-1]
                return np.clip(wb / sig, -6.0, 6.0)
        else:
            e_fit = fit_z[1:, j]
            phi = float(np.clip(np.dot(e_fit[:-1], e_fit[1:]) / max(np.dot(e_fit[:-1], e_fit[:-1]), 1e-8), -0.85, 0.85))
            if abs(phi) < 2.0 / np.sqrt(len(e_fit)):
                phi = 0.0
            w_fit = e_fit[1:] - phi * e_fit[:-1]
            sig = max(float(np.median(np.abs(w_fit - np.median(w_fit))) * 1.4826), 0.05)

            def _apply(blk: np.ndarray, j=j, phi=phi, sig=sig) -> np.ndarray:
                eb = blk[1:, j]
                wb = eb[1:] - phi * eb[:-1]
                return np.clip(wb / sig, -6.0, 6.0)

        res_fit_mat[1:, j] = np.clip(w_fit / sig, -6.0, 6.0)
        res_obs[2:, j] = _apply(obs_z)
        for mi in range(cal_z.shape[0]):
            res_cal[mi, 2:, j] = _apply(cal_z[mi])
        models.append((j, p, phi, sig))

    # Mean shift z-scores using whitened innovations + persistent level term
    w_eff = obs_z.shape[0] - 2
    phi_vec = np.zeros(d)
    for j, _, phi, _ in models:
        phi_vec[j] = phi
    # Residual mean over calibration blocks establishes null distribution
    cal_means = res_cal[:, 2:, :].mean(axis=1)
    mu0 = cal_means.mean(axis=0)
    sd0 = np.maximum(cal_means.std(axis=0), 0.05)
    z_cal = (cal_means - mu0) / sd0
    z_obs = (res_obs[2:, :].mean(axis=0) - mu0) / sd0

    # Shrink empirical innovation covariance toward identity
    cov = np.cov(res_fit_mat[1:], rowvar=False)
    shrink = 0.20
    corr = (1.0 - shrink) * (cov / np.maximum(np.outer(np.sqrt(np.diag(cov)), np.sqrt(np.diag(cov))), 1e-8)) + shrink * np.eye(d)
    prec = np.linalg.inv(corr)

    # Beam search over sparse root subsets S of size 0..min(d, 4)
    def _subset_score(z: np.ndarray, subset: tuple[int, ...]) -> float:
        if not subset:
            return 0.0
        idx = list(subset)
        tau = float(max(w_eff, 4)) * 0.5
        P_ss = prec[np.ix_(idx, idx)]
        # Exact marginal log-likelihood ratio under spike-and-slab prior z_S ~ N(0, tau I)
        M = np.eye(len(idx)) + tau * P_ss
        b_s = (prec[idx] @ z)
        sign, logdet = np.linalg.slogdet(M)
        if sign <= 0:
            return -1e9
        quad = float(b_s @ np.linalg.solve(M, b_s))
        k = len(idx)
        return 0.5 * (tau * quad - logdet) - k * log(2.0) - log(comb(d, k))

    def _best_subset(z: np.ndarray, beam_w: int = 12, kmax: int = 4) -> tuple[tuple[int, ...], float, list[tuple[float, tuple[int, ...]]]]:
        beam: list[tuple[float, tuple[int, ...]]] = [(0.0, ())]
        seen = {()}
        all_scored = [(0.0, ())]
        for _ in range(min(d, kmax)):
            nxt: list[tuple[float, tuple[int, ...]]] = []
            for _, cur in beam:
                last = cur[-1] if cur else -1
                for j in range(last + 1, d):
                    cand = cur + (j,)
                    if cand in seen:
                        continue
                    seen.add(cand)
                    sc = _subset_score(z, cand)
                    nxt.append((sc, cand))
                    all_scored.append((sc, cand))
            if not nxt:
                break
            nxt.sort(key=lambda t: -t[0])
            beam = nxt[:beam_w]
        all_scored.sort(key=lambda t: -t[0])
        return all_scored[0][1], all_scored[0][0], all_scored[:5]

    # Calibration null threshold via max subset score across calibration blocks (finite-sample rank)
    cal_best = np.array([_best_subset(z_cal[mi], beam_w=8, kmax=3)[1] for mi in range(z_cal.shape[0])])
    obs_best, obs_sc, top_alts = _best_subset(z_obs, beam_w=12, kmax=4)
    pval_rank = (1 + int(np.sum(cal_best >= obs_sc))) / (len(cal_best) + 1)
    if pval_rank > 0.05:
        selected: tuple[int, ...] = ()
    else:
        selected = obs_best

    # Latent shared driver diagnostic: if >=2 selected roots have strong positive cross-residual
    # correlation on the observed block AND are NOT connected by a direct edge, flag shared_driver_possible.
    latent_flag = False
    if len(selected) >= 2:
        edge_set = set(edges) | {(v, u) for u, v in edges}
        for i_pos in range(len(selected)):
            for j_pos in range(i_pos + 1, len(selected)):
                u, v = selected[i_pos], selected[j_pos]
                if (u, v) in edge_set:
                    continue
                ru, rv = res_obs[2:, u], res_obs[2:, v]
                su, sv = float(ru.std()), float(rv.std())
                if su > 1e-6 and sv > 1e-6:
                    rcorr = float(np.corrcoef(ru, rv)[0, 1])
                    if rcorr >= 0.45:
                        latent_flag = True
    return {"selected": selected, "pval_rank": pval_rank, "latent_flag": latent_flag}


def run_mechanism_eval(output_path: Path, n_systems: int = 32) -> dict[str, Any]:
    rng = np.random.default_rng(_load_mechanism_seed())
    families = ("linear_dag", "lagged_linear", "nonlinear_tanh", "heavy_tail_ar", "latent_confounded", "dense_diamond")
    methods = ("g3_max", "g4_sparse", "g5_sparse", "g8_beam")
    stats: dict[str, dict[str, dict[str, int]]] = {
        m: {f: {"n": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0, "false_null": 0, "null_n": 0, "latent_hits": 0, "latent_n": 0}
            for f in families}
        for m in methods
    }
    cpu_s = {m: 0.0 for m in methods}

    for family in families:
        for _sys_idx in range(n_systems):
            d = 6
            if family == "dense_diamond":
                edges = [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (4, 5)]
            else:
                edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            # Disjoint normal fit & calibration blocks
            fit = _simulate_system(rng, family, d, 240, (), graph_edges=edges)
            cal = np.stack([_simulate_system(rng, family, d, 24, (), graph_edges=edges) for _ in range(39)])

            # 6 arms: null, 2 singles, 3 pairs (for latent_confounded, 1 arm is latent shared driver)
            arms: list[tuple[tuple[int, ...], tuple[int, int] | None]] = [
                ((), None),
                ((0,), None),
                ((3,), None),
                ((0, 3), None),
                ((1, 4), None),
                (((), (2, 5)) if family == "latent_confounded" else ((2, 5), None)),
            ]
            for truth_nodes, latent_pair in arms:
                obs = _simulate_system(rng, family, d, 24, truth_nodes, latent_pair=latent_pair, graph_edges=edges)
                truth = set(truth_nodes)
                is_null = not truth and latent_pair is None

                for m in methods:
                    t0 = time.process_time()
                    latent_flag = False
                    if m == "g3_max":
                        res = g3.localize(fit, cal, obs, (edges,))
                        pred = set(res.selected)
                    elif m == "g4_sparse":
                        res = g4.localize(fit, cal, obs, (edges,))
                        pred = set(res.selected)
                        latent_flag = bool(res.shared_driver_possible)
                    elif m == "g5_sparse":
                        res = g5.localize(fit, cal, obs, (edges,))
                        pred = set(res.selected)
                        latent_flag = bool(res.shared_driver_possible)
                    else:
                        res = _g8_beam_localize(fit, cal, obs, edges)
                        pred = set(res["selected"])
                        latent_flag = bool(res["latent_flag"])
                    cpu_s[m] += time.process_time() - t0

                    st = stats[m][family]
                    st["n"] += 1
                    if latent_pair is not None:
                        st["latent_n"] += 1
                        if latent_flag:
                            st["latent_hits"] += 1
                        if not pred:
                            st["exact"] += 1
                    else:
                        if pred == truth:
                            st["exact"] += 1
                        st["tp"] += len(pred & truth)
                        st["fp"] += len(pred - truth)
                        st["fn"] += len(truth - pred)
                        if is_null:
                            st["null_n"] += 1
                            if pred:
                                st["false_null"] += 1

    summary: dict[str, Any] = {}
    for m in methods:
        tot_n = sum(s["n"] for s in stats[m].values())
        tot_e = sum(s["exact"] for s in stats[m].values())
        tp = sum(s["tp"] for s in stats[m].values())
        fp = sum(s["fp"] for s in stats[m].values())
        fn = sum(s["fn"] for s in stats[m].values())
        fn_null = sum(s["false_null"] for s in stats[m].values())
        nn = sum(s["null_n"] for s in stats[m].values())
        lh = sum(s["latent_hits"] for s in stats[m].values())
        ln = sum(s["latent_n"] for s in stats[m].values())
        summary[m] = {
            "overall": {
                "n": tot_n, "exact": tot_e, "exact_rate": round(tot_e / tot_n, 4),
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
                "false_null": fn_null, "null_n": nn,
                "latent_hits": lh, "latent_n": ln,
                "cpu_seconds": round(cpu_s[m], 3),
            },
            "by_family": stats[m],
        }

    report = {
        "protocol": "opsblaze-genesis-viii-mechanism-v1",
        "systems_per_family": n_systems,
        "total_trials": len(families) * n_systems * 6,
        "summary": summary,
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_mechanism_eval(Path(".venv/g8/mechanism_results.json"), n_systems=32)
    print(f"=== Mechanism Eval (n={rep['total_trials']}) ===")
    for m, blk in rep["summary"].items():
        ov = blk["overall"]
        print(
            f"  {m:12s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) "
            f"P={ov['precision']} R={ov['recall']} F1={ov['f1']} "
            f"false_null={ov['false_null']}/{ov['null_n']} latent={ov['latent_hits']}/{ov['latent_n']} "
            f"cpu={ov['cpu_seconds']:.2f}s"
        )
