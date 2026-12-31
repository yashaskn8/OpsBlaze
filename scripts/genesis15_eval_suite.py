"""Genesis XV fresh construction-disjoint frozen evaluation suite (xv1).

Verifies all SHA-256 seed commitments in docs/engineering/genesis_xv/design.json BEFORE
generating any population. Zero tuning is permitted on these populations; once executed
and inspected they are marked EXPOSED_REGRESSION_ONLY.

Single-agent procedural isolation disclosed: NOT equivalent to externally controlled eval.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import random
import time
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
from scipy.special import expit

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import run_robust_adaptive_investigation
from backend.investigator.calibration import (
    adapt_prior_shift,
    compute_calibration_metrics,
    fit_concept_shift_calibrator,
    fit_platt,
)
from backend.investigator.domain_ranker import (
    extract_invariant_component_features,
    fit_evidence_conditioned_moe,
)
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.multimodal_fusion import fuse_multimodal_evidence
from backend.investigator.scm_solver import fit_scm_models, localize_scm
from backend.investigator.topology_inference import infer_topology_hypotheses
from scripts.genesis12_eval_suite import NOW
from scripts.genesis13_acquisition import D, H, SENSORS, policy as g13_policy

CACHE = Path(".venv/g15")
DOC = Path("docs/engineering/genesis_xv")


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((DOC / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def _rec(kind: EvidenceSourceKind, svc: str, *, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, payload, availability], sort_keys=True, default=str)
    eid = "xv-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,
        availability=availability, observed_at=NOW - timedelta(seconds=3), ingested_at=NOW, payload=payload,  # type: ignore[arg-type]
    )


def _gen_topology_xv1(rng: np.random.Generator, fam: str) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int]], list[tuple[int, int]], list[dict[str, Any]]]:
    """Fresh topology population disjoint from xiv1 (unseen nonlinearities: arctan/cbrt + lag-1/2)."""
    d_true = 7 if fam == "hidden_intermediate" else int(rng.integers(6, 10))
    if fam == "hidden_intermediate":
        true_edges = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6)]
        parents = [[], [0], [1], [2], [3], [0], [5]]
    else:
        parents = [rng.choice(j, size=min(j, int(rng.integers(0, 3))), replace=False).tolist() for j in range(d_true)]
        true_edges = [(int(i), j) for j, ps in enumerate(parents) for i in ps]
        if len(true_edges) < 4:
            true_edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            parents = [[] for _ in range(d_true)]
            for u, v in true_edges:
                parents[v].append(u)
    coeff = rng.uniform(0.50, 0.90, (d_true, d_true)) * rng.choice([-1.0, 1.0], (d_true, d_true))
    w = int(rng.choice([22, 30, 38]))
    serial = fam == "mixed_nonlinear"

    def draw(n: int, shift: np.ndarray | float = 0.0, latent: bool = False) -> np.ndarray:
        x = rng.standard_t(4.5, (n, d_true)) * 0.7 if serial else rng.normal(size=(n, d_true))
        if serial:
            for t in range(1, n):
                x[t] += 0.50 * x[t - 1]
        x += shift
        if latent:
            x += rng.normal(size=(n, 1)) * np.asarray(shift) * 0.32
        for j, ps in enumerate(parents):
            for i in ps:
                z = x[:, i]
                if fam == "mixed_nonlinear":
                    if (i + j) % 3 == 0:
                        z = np.arctan(z) * 1.4
                    elif (i + j) % 3 == 1:
                        z = np.cbrt(z) * 1.2
                    else:
                        z = np.r_[0.0, z[:-1]]
                x[:, j] += coeff[i, j] * z
        return x

    fit_full = draw(340)
    cal_full = np.stack([draw(w) for _ in range(39)])

    if fam == "hidden_intermediate":
        keep_idx = [0, 2, 3, 4, 5, 6]
        decl_edges = [(1, 2), (2, 3), (0, 4), (4, 5)]
        true_obs_edges = [(0, 1), (1, 2), (2, 3), (0, 4), (4, 5)]
    else:
        keep_idx = list(range(d_true))
        true_obs_edges = list(true_edges)
        if fam == "missing_50":
            decl_edges = true_edges[1::2]
        elif fam == "missing_75":
            decl_edges = true_edges[::4]
        elif fam == "empty_graph":
            decl_edges = []
        elif fam == "wrong_spurious":
            cand = [(i, j) for i in range(d_true) for j in range(i + 1, d_true) if (i, j) not in true_edges]
            rng.shuffle(cand)
            decl_edges = list(true_edges) + cand[: min(4, len(cand))]
        elif fam == "reversed_edges":
            from graphlib import TopologicalSorter
            raw_rev = [(v, u) if (idx % 2 == 0) else (u, v) for idx, (u, v) in enumerate(true_edges)]
            acyc: list[tuple[int, int]] = []
            for u, v in raw_rev:
                adj = {k: set() for k in range(d_true)}
                for a, b in [*acyc, (u, v)]:
                    adj[b].add(a)
                try:
                    list(TopologicalSorter(adj).static_order())
                    acyc.append((u, v))
                except Exception:
                    acyc.append((v, u))
            decl_edges = acyc
        else:
            decl_edges = list(true_edges)

    fit = fit_full[:, keep_idx]
    cal = cal_full[:, :, keep_idx]
    d_obs = len(keep_idx)
    trio = rng.choice(d_obs, 3, replace=False)
    mags = rng.uniform(2.7, 3.9, 3) * rng.choice([-1.0, 1.0], 3)
    arms = []
    for name, sel_sz, shared, noisy in (
        ("null", 0, False, False),
        ("single", 1, False, False),
        ("independent", 2, False, False),
        ("triple", 3, False, False),
        ("shared_constant", 2, True, False),
        ("shared_noisy", 2, True, True),
    ):
        eff_obs = np.zeros(d_obs)
        eff_obs[trio[:sel_sz]] = mags[:sel_sz]
        eff_full = np.zeros(d_true)
        for oi, fi in enumerate(keep_idx):
            eff_full[fi] = eff_obs[oi]
        obs = draw(w, eff_full, noisy)[:, keep_idx]
        lib = {}
        for oi in range(d_obs):
            left = eff_full.copy()
            if not shared:
                left[keep_idx[oi]] = 0.0
            lib[oi] = draw(w, left, noisy)[:, keep_idx]
        arms.append({"name": name, "obs": obs, "lib": lib, "nodes": sorted(int(x) for x in trio[:sel_sz]), "shared": shared})
    return fit, cal, decl_edges, true_obs_edges, arms


def run_topology_xv1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    fams = ("missing_50", "missing_75", "empty_graph", "wrong_spurious", "reversed_edges", "hidden_intermediate", "mixed_nonlinear", "clean_control")
    stats: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    gstats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cpu = {"g13": 0.0, "g15": 0.0}
    for fam in fams:
        for _ in range(18):
            fit, cal, decl, true_e, arms = _gen_topology_xv1(rng, fam)
            scm = fit_scm_models(fit, decl)
            topo0 = infer_topology_hypotheses(fit, arms[1]["obs"], decl)
            tset, sset = set(true_e), set(topo0.selected_edges)
            gstats[fam]["true_edges"] += len(tset)
            gstats[fam]["sel_tp"] += len(sset & tset)
            gstats[fam]["sel_fp"] += len(sset - tset)
            gstats[fam]["competing_graphs_sum"] += len(topo0.competing_graphs)
            for arm in arms:
                eff = set(arm["nodes"])
                t0 = time.process_time()
                r13 = localize_scm(fit, cal, arm["obs"], decl, fitted=scm, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True)
                cpu["g13"] += time.process_time() - t0
                t0 = time.process_time()
                r15 = localize_scm(fit, cal, arm["obs"], decl, fitted=scm, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True, discover_topology=True, extended_bases=True, empirical_restoration_gates=True)
                cpu["g15"] += time.process_time() - t0
                for tag, r in (("g13", r13), ("g15", r15)):
                    for grp in ("all", fam):
                        s = stats[(grp, tag)]
                        s["n"] += 1
                        s["loc_exact"] += int(set(r.localized_nodes) == eff)
                        if arm["shared"]:
                            s["sh_n"] += 1
                            s["sh_obs_indep"] += int(r.independent_certified)
                            if len(r.localized_nodes) > 1:
                                req = {j: arm["lib"][j] for j in r.localized_nodes}
                                fol = localize_scm(
                                    fit, cal, arm["obs"], decl, fitted=scm, mode="bma_student_t", alpha=0.025,
                                    suppress_confounded_roots=True, partial_identification=True, isolation_windows=req,
                                    discover_topology=(tag == "g15"), extended_bases=(tag == "g15"), empirical_restoration_gates=(tag == "g15"),
                                )
                                s["sh_rest_indep"] += int(fol.independent_certified)
                        else:
                            s["id_n"] += 1
                            if len(r.localized_nodes) > 1:
                                req = {j: arm["lib"][j] for j in r.localized_nodes}
                                fol = localize_scm(
                                    fit, cal, arm["obs"], decl, fitted=scm, mode="bma_student_t", alpha=0.025,
                                    suppress_confounded_roots=True, partial_identification=True, isolation_windows=req,
                                    discover_topology=(tag == "g15"), extended_bases=(tag == "g15"), empirical_restoration_gates=(tag == "g15"),
                                )
                            else:
                                fol = r
                            s["cov"] += int(fol.identifiability_status == "IDENTIFIABLE")
                            s["unc"] += int(fol.identifiability_status == "IDENTIFIABLE" and set(fol.selected) == eff)
        print(f"  [topology_xv1] {fam:20s}: g13={stats[(fam,'g13')]['loc_exact']}/108 g15={stats[(fam,'g15')]['loc_exact']}/108 sh_o={stats[(fam,'g15')]['sh_obs_indep']} sh_r={stats[(fam,'g15')]['sh_rest_indep']}", flush=True)
    return {
        "families": {f: {"g13": dict(stats[(f, "g13")]), "g15": dict(stats[(f, "g15")]), "graph": dict(gstats[f])} for f in ("all", *fams)},
        "cpu_seconds": {k: round(v, 2) for k, v in cpu.items()},
        "cpu_ratio": round(cpu["g15"] / max(cpu["g13"], 1e-6), 2),
    }


def run_topology_misspec_xv1(seed_hex: str) -> dict[str, Any]:
    """Stress CPDAG detection on feedback loops, lag-2, normal latent confounding, and regime shift."""
    rng = np.random.default_rng(int(seed_hex, 16))
    res: dict[str, dict[str, Any]] = {}
    n_rep = 20
    # 1. Feedback loop: 0_{t-1} -> 1_t and 1_{t-1} -> 0_t
    fb_det = 0
    for _ in range(n_rep):
        x = rng.normal(size=(320, 6))
        for t in range(1, 320):
            x[t, 0] += 0.40 * x[t - 1, 0] + 0.45 * x[t - 1, 1]
            x[t, 1] += 0.40 * x[t - 1, 1] + 0.45 * x[t - 1, 0]
            x[t, 2] += 0.55 * x[t, 1]
        tp = infer_topology_hypotheses(x, None, [])
        fb_det += int((0, 1) in tp.feedback_pairs or (1, 0) in tp.feedback_pairs)
    res["feedback_loop"] = {"detected_feedback_pair": fb_det, "n": n_rep, "rate": round(fb_det / n_rep, 4)}

    # 2. Lag-2 dependency (not directly modeled by lag-1 VAR): honestly test detection & false edges!
    l2_hit = l2_fp = 0
    for _ in range(n_rep):
        x = rng.normal(size=(320, 6))
        for t in range(2, 320):
            x[t, 1] += 0.70 * x[t - 2, 0]
            x[t, 3] += 0.65 * x[t, 2]
        tp = infer_topology_hypotheses(x, None, [])
        es = set(tp.selected_edges)
        l2_hit += int((0, 1) in es or (1, 0) in es)
        l2_fp += len(es - {(0, 1), (1, 0), (2, 3), (3, 2)})
    res["lag2_unmodeled_stress"] = {"edge_detected_either_dir": l2_hit, "n": n_rep, "false_edges_total": l2_fp}

    # 3. Normal-history latent confounder driving 3 nodes simultaneously
    nc_flag = nc_pair = 0
    for _ in range(n_rep):
        u = rng.normal(size=(320, 1))
        x = rng.normal(size=(320, 6)) * 0.45
        x[:, 0] += 1.4 * u[:, 0]
        x[:, 1] += 1.4 * u[:, 0]
        x[:, 2] += 1.4 * u[:, 0]
        x[:, 4] += 0.6 * x[:, 3]
        tp = infer_topology_hypotheses(x, None, [])
        nc_flag += int(tp.normal_latent_eigen_excess > 0.15 or len(tp.normal_confounded_pairs) > 0)
        nc_pair += len(tp.normal_confounded_pairs)
    res["normal_history_latent_confounder"] = {"flagged_excess_or_pair": nc_flag, "n": n_rep, "total_confounded_pairs": nc_pair, "note": "Confounder-induced clique may also be absorbed into skeleton; flagged=MP excess or non-adjacent pair"}

    # 4. Mid-history architecture change (first 160 rows: 0->1->2; last 160 rows: 0->3->4)
    ch_amb = ch_01 = ch_03 = 0
    for _ in range(n_rep):
        x = rng.normal(size=(320, 6))
        x[:160, 1] += 0.75 * x[:160, 0]
        x[:160, 2] += 0.75 * x[:160, 1]
        x[160:, 3] += 0.75 * x[160:, 0]
        x[160:, 4] += 0.75 * x[160:, 3]
        tp = infer_topology_hypotheses(x, None, [])
        es = set(tp.selected_edges)
        ch_01 += int((0, 1) in es or (1, 0) in es)
        ch_03 += int((0, 3) in es or (3, 0) in es)
        ch_amb += int(len(tp.ambiguous_edges) > 0)
    res["changing_architecture_mid_history"] = {"edge_01_present": ch_01, "edge_03_present": ch_03, "had_ambiguous_edges": ch_amb, "n": n_rep}
    print("  [topology_misspec_xv1]", res, flush=True)
    return res


def run_adaptive_xv1(seed_hex: str) -> dict[str, Any]:
    """Fresh adaptive population with 5-6 services (triggers scalable planner!), false-negative sensors, random costs 1..6."""
    rng = random.Random(int(seed_hex, 16))
    groups = ("mixed", "silent", "misleading", "shared", "single", "clean", "repeated", "false_negative_drop")
    res: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for _ in range(56):
        keys = list(SENSORS)
        n_svc = rng.choice([5, 6, 7])
        names = [f"node-{rng.randrange(10**8)}" for _ in range(n_svc)]
        gw, a, b, c = names[0], names[1], names[2], names[3]
        healthy = names[4]
        for group in groups:
            costs = {H: 1, D: rng.randint(1, 2), **{k: rng.randint(1, 6) for k in keys}}
            menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {k: [] for k in costs}
            truth: set[tuple[str, str]] = set()
            edges = [[gw, a], [gw, b], [b, c]] + [[gw, x] for x in names[4:]]
            if group == "shared":
                menu[H] = [_rec(H, s, healthy=False, status_code=503) for s in (a, b)] + [_rec(H, c, availability="UNAVAILABLE")]
                edges = [[a, c], [b, c]]
            elif group == "clean":
                menu[H] = [_rec(H, s, healthy=True, status_code=200) for s in names]
            else:
                menu[H] = [_rec(H, gw, healthy=False, status_code=502)]
                ks = rng.sample(keys, 1 if group == "single" else 2)
                if group == "repeated":
                    ks[1] = ks[0]
                for idx_s, (s, k) in enumerate(zip((a, b), ks, strict=False)):
                    fc, payload, hint = SENSORS[k]
                    if group == "silent" or (group != "misleading" and rng.random() < 0.35):
                        hint = {}
                    elif group == "misleading" and s == a:
                        hint = SENSORS[rng.choice([u for u in keys if u != k])][2]
                    menu[H].append(_rec(H, s, healthy=False, status_code=503, body_fields=hint))
                    if group == "false_negative_drop" and idx_s == 0:
                        # Sensor reports UNAVAILABLE rather than negative (must never certify s!).
                        menu[k].append(_rec(k, s, availability="UNAVAILABLE"))
                    else:
                        menu[k].append(_rec(k, s, **payload))
                        truth.add((s, fc))
                for extra in names[5:]:
                    menu[H].append(_rec(H, extra, healthy=True, status_code=200))
            menu[D] = [_rec(D, gw, edges=edges)]
            for k, pl in (
                ("postgresql_observation", {"reachable": True, "contended": False}),
                ("resource_queue_metrics", {"saturated": False}),
                ("deployment_config_change", {"config_mismatch": False}),
                ("application_logs", {"total_lines": 80, "error_count": 0, "error_ratio": 0.0, "error_categories": {}}),
            ):
                if not menu[k]:
                    menu[k] = [_rec(k, healthy, **pl)]

            def _ok(rep: Any, certified: Any = None, _grp: str = group, _tr: set[tuple[str, str]] = truth) -> bool:
                rc = certified if certified is not None else rep.root_causes
                if _grp == "shared":
                    return rep.decision == "ABSTAIN" and not rc
                if _grp == "false_negative_drop":
                    got = {(r["service"], r["fault_class"]) for r in rc}
                    return got == _tr
                return rep.decision != "ABSTAIN" and {(r["service"], r["fault_class"]) for r in rc} == _tr

            feas = any(
                _ok(ce.analyze_operational_evidence([r for k in (H, D, *ks_sub) for r in menu[k]], now=NOW, detect_latent_confounders=True))
                for sz in range(3) for ks_sub in itertools.combinations(SENSORS, sz)
                if sum(costs[k] for k in (H, D, *ks_sub)) <= 10
            )
            for m in ("fixed", "g15_robust"):
                if m == "g15_robust":
                    out = run_robust_adaptive_investigation(available_probes=menu, probe_costs=costs, max_probes=4, max_cost_units=10, now=NOW)
                    rep, used, rc_use = out["report"], out["probed_kinds"], out["certifiable_root_causes"]
                else:
                    rep, used = g13_policy(menu, costs, "fixed")
                    rc_use = rep.root_causes
                cost = sum(costs[k] for k in used)
                assert len(used) <= 4 and cost <= 10
                ok_v = int(_ok(rep, certified=rc_use))
                got_rc = {(r["service"], r["fault_class"]) for r in rc_use}
                fc = int((group == "shared" and bool(got_rc)) or (group == "false_negative_drop" and bool(got_rc - truth)))
                for g in ("all", group):
                    res[g][m].update(n=1, ok=ok_v, feasible=int(feas), cost=cost, fc=fc)
    print("  [adaptive_xv1] ALL:", {k: dict(v) for k, v in res["all"].items()}, flush=True)
    return {g: {m: dict(c) for m, c in ms.items()} for g, ms in res.items()}


def run_calibration_xv1(seed_hex: str) -> dict[str, Any]:
    """Fresh calibration suite (disjoint sin*exp + tanh nonlinearity) with worst-group ECE & conformal coverage."""
    rng = np.random.default_rng(int(seed_hex, 16))
    out: dict[str, Any] = {}
    for fam in ("prevalence", "covariate", "intercept", "slope", "nonlinear"):
        by_n: dict[str, dict[str, list[float]]] = {str(nt): defaultdict(list) for nt in (0, 25, 50, 100, 200, 500)}
        for _ in range(24):
            slope = rng.uniform(0.70, 1.70)
            x = rng.normal(0.0, 1.8, 1000)
            y = rng.binomial(1, expit(slope * x))
            z = rng.normal(0.0, 1.8, 2525)
            logits = slope * z
            d = rng.choice([-1.0, 1.0])
            if fam == "prevalence":
                y = rng.binomial(1, 0.5, len(x))
                x = rng.normal(2.0 * y - 1.0, 1.25)
                ans = rng.binomial(1, 0.5 + d * 0.30, len(z))
                z = rng.normal(2.0 * ans - 1.0, 1.25)
            elif fam == "covariate":
                z += d * 1.35
                ans = rng.binomial(1, expit(slope * z))
            elif fam == "intercept":
                ans = rng.binomial(1, expit(logits + d * rng.uniform(0.8, 1.7)))
            elif fam == "slope":
                ans = rng.binomial(1, expit(logits * rng.choice([0.40, 1.95])))
            else:
                ans = rng.binomial(1, expit(logits + d * (1.6 * np.sin(1.9 * z) * np.exp(-0.12 * z * z) + 0.6 * np.tanh(1.5 * z))))
            tx, ty = z[525:], ans[525:].tolist()
            ty_arr = np.asarray(ty, dtype=int)
            lo_mask = tx < np.median(tx)
            hi_mask = ~lo_mask
            for nt in (0, 25, 50, 100, 200, 500):
                cal = fit_concept_shift_calibrator(x, y, z[:nt], ans[:nt])
                p = cal.predict_array(tx)
                if fam == "prevalence" and nt == 0:
                    p = np.asarray(adapt_prior_shift(p.tolist(), source_prior=float(y.mean()), target_probs=cal.predict_array(z[:225]).tolist()))
                m = compute_calibration_metrics(p.tolist(), ty)
                m_lo = compute_calibration_metrics(p[lo_mask].tolist(), ty_arr[lo_mask].tolist())
                m_hi = compute_calibration_metrics(p[hi_mask].tolist(), ty_arr[hi_mask].tolist())
                # Conformal 90% prediction-set coverage (binary APS: include label whose predicted p >= 1 - q90).
                if nt >= 25:
                    p_cal_nt = cal.predict_array(z[:nt])
                    nc = np.where(ans[:nt] == 1, 1.0 - p_cal_nt, p_cal_nt)
                    q = float(np.quantile(nc, min(1.0, math.ceil((nt + 1) * 0.90) / nt)))
                    cov = float(np.mean(np.where(ty_arr == 1, 1.0 - p <= q, p <= q)))
                else:
                    cov = float("nan")
                by_n[str(nt)]["ece"].append(m["ece"])
                by_n[str(nt)]["ace"].append(m["ace"])
                by_n[str(nt)]["brier"].append(m["brier"])
                by_n[str(nt)]["nll"].append(m["nll"])
                by_n[str(nt)]["high_conf_err"].append(m["incorrect_high_conf_rate"])
                by_n[str(nt)]["worst_group_ece"].append(max(m_lo["ece"], m_hi["ece"]))
                if math.isfinite(cov):
                    by_n[str(nt)]["conformal_cov_90"].append(cov)
                if nt >= 25:
                    pl = fit_platt(z[:nt].tolist(), ans[:nt].tolist())
                    mp = compute_calibration_metrics([pl.predict(float(v)) for v in tx], ty)
                    by_n[str(nt)]["platt_ece"].append(mp["ece"])
        out[fam] = {nt: {k: round(float(np.mean(vs)), 5) for k, vs in dm.items() if vs} for nt, dm in by_n.items()}
        print(f"  [calibration_xv1] {fam:10s} n=0:{out[fam]['0']['ece']:.4f} n=200:{out[fam]['200']['ece']:.4f}(wg:{out[fam]['200']['worst_group_ece']:.4f},cov:{out[fam]['200']['conformal_cov_90']:.3f}) n=500:{out[fam]['500']['ece']:.4f}", flush=True)
    return out


def run_rcaeval_synth_xv1(seed_hex: str) -> dict[str, Any]:
    """Fresh construction-disjoint multi-architecture RCAEval-style benchmark (no dataset IDs!)."""
    rng = np.random.default_rng(int(seed_hex, 16))
    # 3 distinct synthetic architectures (source A: 8 svcs, source B: 12 svcs; heldout C: 15 svcs unfamiliar!).
    def _gen_arch(n_svc: int, n_inc: int, tag: str, fault_mix: str) -> list[dict[str, Any]]:
        incs = []
        for ii in range(n_inc):
            svcs = [f"{tag}_s{j}" for j in range(n_svc)]
            truth = svcs[int(rng.integers(n_svc))]
            is_code = (fault_mix == "code") or (fault_mix == "mixed" and ii % 2 == 0)
            wins: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
            m_scores: dict[str, float] = {}
            log_nov: dict[str, float] = {}
            tr_self: dict[str, float] = {}
            for s in svcs:
                pre_c = rng.normal(20.0, 2.0, 30)
                pre_l = rng.normal(50.0, 5.0, 30)
                if s == truth:
                    if is_code:
                        post_c = rng.normal(21.5, 2.5, 15)  # weak metric shift!
                        post_l = rng.normal(58.0, 9.0, 15)
                        log_nov[s] = float(rng.uniform(2.0, 5.0))
                        tr_self[s] = float(rng.uniform(2.5, 6.0))
                    else:
                        post_c = rng.normal(38.0, 3.0, 15)  # strong infra shift
                        post_l = rng.normal(95.0, 10.0, 15)
                        log_nov[s] = float(rng.uniform(0.0, 0.8))
                        tr_self[s] = float(rng.uniform(4.0, 9.0))
                else:
                    # Downstream correlated caller noise!
                    sym = rng.random() < 0.30
                    post_c = rng.normal(25.0 if sym else 20.0, 2.5, 15)
                    post_l = rng.normal(68.0 if sym else 50.0, 7.0, 15)
                    log_nov[s] = float(rng.uniform(0.0, 1.0))
                    tr_self[s] = float(rng.uniform(0.0, 2.0))
                wins[(s, "metric_a")] = (pre_c, post_c)
                wins[(s, "metric_b")] = (pre_l, post_l)
                m_scores[s] = float(abs(np.mean(post_c) - np.mean(pre_c)) / max(np.std(pre_c), 0.1))
            inv_f = extract_invariant_component_features(wins, include_semantic_families=False)
            incs.append({"id": f"{tag}-{ii}", "grp": tag, "truth": truth, "inv": inv_f, "m": m_scores, "lnov": log_nov, "tself": tr_self, "svcs": svcs})
        return incs

    tr_a = _gen_arch(8, 60, "archA", "infra")
    tr_b = _gen_arch(12, 60, "archB", "mixed")
    te_c = _gen_arch(15, 90, "archC_unseen", "mixed")
    moe = fit_evidence_conditioned_moe(
        [(x["inv"], x["truth"], x["grp"]) for x in tr_a + tr_b],
        incident_ids=[x["id"] for x in tr_a + tr_b],
        include_linear=True, n_jobs=2, seed=15,
    )
    preds = moe.predict_batch([x["inv"] for x in te_c])
    st_preds = moe.base_ensemble.predict_batch([x["inv"] for x in te_c])
    m_only = [sorted(x["svcs"], key=lambda s: (-x["m"][s], s)) for x in te_c]
    mm_g = [fuse_multimodal_evidence(x["svcs"], metric_scores=x["m"], trace_self_lat_z=x["tself"], log_novel_score=x["lnov"])[0] for x in te_c]
    truths = [x["truth"] for x in te_c]
    out = {
        "n_test": len(te_c),
        "moe_use_gating": moe.use_gating,
        "moe_static_nll": moe.static_nll,
        "moe_gated_nll": moe.gated_nll,
        "metrics_only_top1": sum(o[:1] == [y] for o, y in zip(m_only, truths)),
        "multimodal_gated_top1": sum(o[:1] == [y] for o, y in zip(mm_g, truths)),
        "static_ensemble_top1": sum(p.order[:1] == [y] for p, y in zip(st_preds, truths)),
        "moe_g15_top1": sum(p.order[:1] == [y] for p, y in zip(preds, truths)),
    }
    print("  [rcaeval_synth_xv1]", out, flush=True)
    return out


def run_forecast_xv1(seed_hex: str) -> dict[str, Any]:
    """Fresh precursor-identifiability test separating drift-precursor vs zero-precursor shocks."""
    rng = np.random.default_rng(int(seed_hex, 16))
    # 30 days at 1-minute cadence -> 43,200 steps.
    n = 43200
    x = rng.normal(0.0, 1.0, n)
    y = np.zeros(n, dtype=int)
    onset_times: list[tuple[int, str]] = []
    # Place 60 incidents: 30 with genuine 10-min precursor drift, 30 sudden zero-precursor shocks!
    slots = sorted(rng.choice(np.arange(120, n - 60), size=60, replace=False))
    # Keep minimum 120-min spacing.
    filtered = []
    for s in slots:
        if not filtered or s - filtered[-1] >= 120:
            filtered.append(int(s))
    for idx, t in enumerate(filtered):
        if idx % 2 == 0:
            # Gradual precursor ramp over [t-12, t)
            x[t - 12 : t] += np.linspace(0.5, 3.2, 12)
            onset_times.append((t, "precursor_drift"))
        else:
            onset_times.append((t, "zero_precursor"))
        y[t] = 1
    # Strict causal rolling mean (past 5 min only — zero future leakage!).
    cs = np.cumsum(np.r_[0.0, x])
    score = (cs[5:] - cs[:-5]) / 5.0
    score = np.r_[np.zeros(4), score]
    # Split chronologically: first half calibrates threshold for FA/day budget, second half tests!
    mid = n // 2
    bg_h1 = np.ones(mid, dtype=bool)
    for t, _ in onset_times:
        if t < mid:
            bg_h1[max(0, t - 15) : min(mid, t + 15)] = False
    days_h1 = mid / 1440.0
    out: dict[str, Any] = {"n_test_onsets": sum(1 for t, _ in onset_times if t >= mid)}
    for fa_budget in (0.1, 1.0, 5.0):
        # Binary-search episode threshold achieving <= fa_budget false episodes/day on h1.
        lo, hi = 0.0, 5.0
        for _ in range(25):
            th = 0.5 * (lo + hi)
            ep = int(np.sum((score[:mid] >= th) & np.r_[True, score[: mid - 1] < th] & bg_h1))
            if ep / days_h1 > fa_budget:
                lo = th
            else:
                hi = th
        thr = hi
        hits_p = tot_p = hits_z = tot_z = 0
        leads = []
        bg_h2 = np.ones(n - mid, dtype=bool)
        for t, kind in onset_times:
            if t < mid:
                continue
            bg_h2[max(0, t - mid - 15) : min(n - mid, t - mid + 15)] = False
            window = score[t - 10 : t]
            pos = np.flatnonzero(window >= thr)
            hit = len(pos) > 0
            if hit:
                leads.append(int(10 - pos[0]))
            if kind == "precursor_drift":
                tot_p += 1
                hits_p += int(hit)
            else:
                tot_z += 1
                hits_z += int(hit)
        fa_h2 = int(np.sum((score[mid:] >= thr) & np.r_[True, score[mid:-1] < thr] & bg_h2)) / ((n - mid) / 1440.0)
        out[f"fa_{fa_budget}"] = {
            "thr": round(thr, 3),
            "precursor_recall": f"{hits_p}/{tot_p}",
            "zero_precursor_recall": f"{hits_z}/{tot_z}",
            "test_fa_per_day": round(fa_h2, 3),
            "mean_lead_min": round(float(np.mean(leads)), 2) if leads else None,
        }
    print("  [forecast_xv1]", out, flush=True)
    return out


def run_topology_scaling() -> dict[str, Any]:
    """Latency/CPU/memory scaling benchmark across d = 6, 12, 24, 48 (zero thread oversubscription)."""
    rng = np.random.default_rng(1515)
    out: dict[str, Any] = {}
    for d, reps in ((6, 10), (12, 8), (24, 5), (48, 3)):
        lats = []
        cpus = []
        for _ in range(reps):
            x = rng.normal(size=(240, d))
            edges = [(i, i + 1) for i in range(d - 1)]
            for u, v in edges:
                x[:, v] += 0.65 * x[:, u]
            obs = rng.normal(size=(28, d))
            obs[:, 0] += 3.2
            for u, v in edges:
                obs[:, v] += 0.65 * obs[:, u]
            tw0 = time.perf_counter()
            tc0 = time.process_time()
            infer_topology_hypotheses(x, obs, edges[::2])
            lats.append((time.perf_counter() - tw0) * 1000.0)
            cpus.append((time.process_time() - tc0) * 1000.0)
        out[f"d_{d}"] = {
            "reps": reps,
            "median_ms": round(float(np.median(lats)), 2),
            "p95_ms": round(float(np.quantile(lats, 0.95)), 2),
            "p99_ms": round(float(np.quantile(lats, 0.99)), 2),
            "mean_cpu_ms": round(float(np.mean(cpus)), 2),
        }
    print("  [topology_scaling]", out, flush=True)
    return out


def main() -> None:
    t0 = time.perf_counter()
    seeds = _load_seeds()
    res = {
        "protocol": "opsblaze-genesis-xv-fresh-xv1",
        "topology_xv1": run_topology_xv1(seeds["topology_xv1"]),
        "topology_misspec_xv1": run_topology_misspec_xv1(seeds["topology_misspec_xv1"]),
        "adaptive_xv1": run_adaptive_xv1(seeds["adaptive_xv1"]),
        "calibration_xv1": run_calibration_xv1(seeds["calibration_xv1"]),
        "rcaeval_synth_xv1": run_rcaeval_synth_xv1(seeds["rcaeval_synth_xv1"]),
        "forecast_xv1": run_forecast_xv1(seeds["forecast_xv1"]),
        "topology_scaling": run_topology_scaling(),
    }
    res["wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "suite_results_xv1.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (DOC / "suite_results_xv1.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("DONE suite_results_xv1.json in", res["wall_seconds"], "s", flush=True)


if __name__ == "__main__":
    main()
