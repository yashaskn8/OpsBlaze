"""Genesis XIV fresh construction-disjoint frozen evaluation suite (xiv1).

Verifies all SHA-256 seed commitments in docs/engineering/genesis_xiv/design.json.
Covers:
1. `topology_xiv1`: 50% missing, 75% missing, 100% empty graph, wrong/spurious edges,
   reversed edges, hidden intermediate service, mixed nonlinear (leaky-ReLU + softsign +
   lagged heavy-tail), and clean control — paired with shared_constant & shared_noisy!
2. `adaptive_xiv1`: randomized costs, misleading hints, repeated mechanisms, silent,
   single, clean, shared dependency, and unavailable/empty probe responses!
3. `calibration_xiv1`: 5 regimes (`prevalence`, `covariate`, `intercept`, `slope`,
   `nonlinear_concept`) across verified target-label budgets `n = 0, 25, 50, 100, 200, 500`.

Single-agent procedural isolation disclosed: NOT equivalent to externally controlled eval.
"""

from __future__ import annotations

import hashlib
import itertools
import json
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
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.scm_solver import fit_scm_models, localize_scm
from backend.investigator.topology_inference import infer_topology_hypotheses
from scripts.genesis12_eval_suite import NOW
from scripts.genesis13_acquisition import D, H, SENSORS, policy as g13_policy

CACHE = Path(".venv/g14")
DOC = Path("docs/engineering/genesis_xiv")


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((DOC / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def _rec(kind: EvidenceSourceKind, svc: str, *, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, payload, availability], sort_keys=True, default=str)
    eid = "xiv-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,
        availability=availability, observed_at=NOW - timedelta(seconds=3), ingested_at=NOW, payload=payload,  # type: ignore[arg-type]
    )


def _gen_topology_system(rng: np.random.Generator, fam: str) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int]], list[tuple[int, int]], list[dict[str, Any]]]:
    d_true = 7 if fam == "hidden_intermediate" else int(rng.integers(6, 9))
    parents = [rng.choice(j, size=min(j, int(rng.integers(0, 3))), replace=False) for j in range(d_true)]
    if fam == "hidden_intermediate":
        # Guarantee chain 0 -> 1(hidden) -> 2 plus branching on observed nodes!
        true_edges = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6)]
        parents = [[], [0], [1], [2], [3], [0], [5]]
    else:
        true_edges = [(int(i), j) for j, ps in enumerate(parents) for i in ps]
        if len(true_edges) < 4:
            true_edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            parents = [[] for _ in range(d_true)]
            for u, v in true_edges:
                parents[v].append(u)
    coeff = rng.uniform(0.45, 0.85, (d_true, d_true)) * rng.choice([-1.0, 1.0], (d_true, d_true))
    w = int(rng.choice([20, 28, 36]))
    serial = fam == "mixed_nonlinear"

    def draw(n: int, shift: np.ndarray | float = 0.0, latent: bool = False) -> np.ndarray:
        x = rng.standard_t(4.0, (n, d_true)) * 0.7 if serial else rng.normal(size=(n, d_true))
        if serial:
            for t in range(1, n):
                x[t] += 0.55 * x[t - 1]
        x += shift
        if latent:
            x += rng.normal(size=(n, 1)) * np.asarray(shift) * 0.30
        for j, ps in enumerate(parents):
            for i in ps:
                z = x[:, i]
                if fam == "mixed_nonlinear":
                    if (i + j) % 3 == 0:
                        z = np.maximum(z, 0.25 * z)
                    elif (i + j) % 3 == 1:
                        z = 2.0 * z / (1.0 + np.abs(z))
                    else:
                        z = np.r_[0.0, z[:-1]]
                x[:, j] += coeff[i, j] * z
        return x

    fit_full = draw(320)
    cal_full = np.stack([draw(w) for _ in range(39)])

    if fam == "hidden_intermediate":
        keep_idx = [0, 2, 3, 4, 5, 6]  # node 1 is completely unobserved!
        decl_edges = [(1, 2), (2, 3), (0, 4), (4, 5)]  # omits implied 0 -> 2 (remapped 0 -> 1)!
        true_obs_edges = [(0, 1), (1, 2), (2, 3), (0, 4), (4, 5)]
    else:
        keep_idx = list(range(d_true))
        true_obs_edges = list(true_edges)
        if fam == "missing_50":
            decl_edges = true_edges[::2]
        elif fam == "missing_75":
            decl_edges = true_edges[::4]
        elif fam == "empty_graph":
            decl_edges = []
        elif fam == "wrong_spurious":
            cand = [(i, j) for i in range(d_true) for j in range(i + 1, d_true) if (i, j) not in true_edges]
            rng.shuffle(cand)
            decl_edges = list(true_edges) + cand[: min(3, len(cand))]
        elif fam == "reversed_edges":
            decl_edges = [(v, u) if (idx % 2 == 0) else (u, v) for idx, (u, v) in enumerate(true_edges)]
            # Ensure declared edges remain acyclic for legacy comparator!
            acyc: list[tuple[int, int]] = []
            for u, v in decl_edges:
                adj = {k: set() for k in range(d_true)}
                for a, b in [*acyc, (u, v)]:
                    adj[b].add(a)
                try:
                    from graphlib import TopologicalSorter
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
    mags = rng.uniform(2.6, 3.8, 3) * rng.choice([-1.0, 1.0], 3)
    arms: list[dict[str, Any]] = []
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
        arms.append({
            "name": name,
            "obs": obs,
            "lib": lib,
            "nodes": sorted(int(x) for x in trio[:sel_sz]),
            "shared": shared,
        })
    return fit, cal, decl_edges, true_obs_edges, arms


def run_topology_xiv1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    fams = ("missing_50", "missing_75", "empty_graph", "wrong_spurious", "reversed_edges", "hidden_intermediate", "mixed_nonlinear", "clean_control")
    stats: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    graph_stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cpu = {"g13": 0.0, "g14": 0.0}
    for fam in fams:
        for _ in range(18):
            fit, cal, decl_edges, true_edges, arms = _gen_topology_system(rng, fam)
            scm_g13 = fit_scm_models(fit, decl_edges)
            # Check edge reconstruction quality on the first non-null arm.
            topo0 = infer_topology_hypotheses(fit, arms[1]["obs"], decl_edges)
            t_set = set(true_edges)
            d_set = set(decl_edges)
            s_set = set(topo0.selected_edges)
            graph_stats[fam]["true_edges"] += len(t_set)
            graph_stats[fam]["decl_tp"] += len(d_set & t_set)
            graph_stats[fam]["sel_tp"] += len(s_set & t_set)
            graph_stats[fam]["sel_fp"] += len(s_set - t_set)
            for arm in arms:
                eff = set(arm["nodes"])
                t0 = time.process_time()
                r13 = localize_scm(fit, cal, arm["obs"], decl_edges, fitted=scm_g13, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True)
                cpu["g13"] += time.process_time() - t0
                t0 = time.process_time()
                r14 = localize_scm(fit, cal, arm["obs"], decl_edges, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True, discover_topology=True, extended_bases=True, empirical_restoration_gates=True)
                cpu["g14"] += time.process_time() - t0
                for tag, r in (("g13", r13), ("g14", r14)):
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
                                    fit, cal, arm["obs"], decl_edges, mode="bma_student_t", alpha=0.025,
                                    suppress_confounded_roots=True, partial_identification=True, isolation_windows=req,
                                    fitted=scm_g13 if tag == "g13" else None,
                                    discover_topology=(tag == "g14"), extended_bases=(tag == "g14"), empirical_restoration_gates=(tag == "g14"),
                                )
                                s["sh_rest_indep"] += int(fol.independent_certified)
                                s["sh_rest_any"] += int(bool(fol.selected))
                        else:
                            s["id_n"] += 1
                            if len(r.localized_nodes) > 1:
                                req = {j: arm["lib"][j] for j in r.localized_nodes}
                                fol = localize_scm(
                                    fit, cal, arm["obs"], decl_edges, mode="bma_student_t", alpha=0.025,
                                    suppress_confounded_roots=True, partial_identification=True, isolation_windows=req,
                                    fitted=scm_g13 if tag == "g13" else None,
                                    discover_topology=(tag == "g14"), extended_bases=(tag == "g14"), empirical_restoration_gates=(tag == "g14"),
                                )
                            else:
                                fol = r
                            s["cov"] += int(fol.identifiability_status == "IDENTIFIABLE")
                            s["unc"] += int(fol.identifiability_status == "IDENTIFIABLE" and set(fol.selected) == eff)
        print(f"  [topology_xiv1] {fam} g13_loc={stats[(fam,'g13')]['loc_exact']}/{stats[(fam,'g13')]['n']} g14_loc={stats[(fam,'g14')]['loc_exact']}/{stats[(fam,'g14')]['n']} sh_rest={stats[(fam,'g14')]['sh_rest_indep']}", flush=True)
    return {
        "families": {f: {"g13": dict(stats[(f, "g13")]), "g14": dict(stats[(f, "g14")]), "graph": dict(graph_stats[f])} for f in ("all", *fams)},
        "cpu_seconds": {k: round(v, 2) for k, v in cpu.items()},
    }


def run_adaptive_xiv1(seed_hex: str) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    groups = ("mixed", "silent", "misleading", "shared", "single", "clean", "repeated", "partial_unavailable")
    res: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for _ in range(48):
        keys = list(SENSORS)
        names = [f"svc-{rng.randrange(10**8)}" for _ in range(5)]
        gw, a, b, c, healthy = names
        for group in groups:
            costs = {H: 1, D: rng.randint(1, 2), **{k: rng.randint(1, 5) for k in keys}}
            menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {k: [] for k in costs}
            truth: set[tuple[str, str]] = set()
            edges = [[gw, a], [gw, b], [b, c]] if rng.randrange(2) else [[gw, a], [gw, c], [gw, b]]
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
                    if group == "partial_unavailable" and idx_s == 0:
                        menu[k].append(_rec(k, s, availability="UNAVAILABLE"))
                    else:
                        menu[k].append(_rec(k, s, **payload))
                        truth.add((s, fc))
            menu[D] = [_rec(D, gw, edges=edges)]
            for k, pl in (("postgresql_observation", {"reachable": True, "contended": False}), ("resource_queue_metrics", {"saturated": False}), ("deployment_config_change", {"config_mismatch": False}), ("application_logs", {"total_lines": 80, "error_count": 0, "error_ratio": 0.0, "error_categories": {}})):
                if not menu[k]:
                    menu[k] = [_rec(k, healthy, **pl)]

            def _ok(rep: Any, tr: set[tuple[str, str]] = truth, grp: str = group, certified: Any = None) -> bool:
                rc = certified if certified is not None else rep.root_causes
                if grp == "shared":
                    return rep.decision == "ABSTAIN" and not rc
                if grp == "partial_unavailable":
                    got = {(r["service"], r["fault_class"]) for r in rc}
                    return len(got - tr) == 0 and got == tr
                return rep.decision != "ABSTAIN" and {(r["service"], r["fault_class"]) for r in rc} == tr

            feas = any(
                _ok(ce.analyze_operational_evidence([r for k in (H, D, *ks_sub) for r in menu[k]], now=NOW, detect_latent_confounders=True))
                for sz in range(3) for ks_sub in itertools.combinations(SENSORS, sz)
                if sum(costs[k] for k in (H, D, *ks_sub)) <= 9
            )
            for m in ("fixed", "xii", "joint", "g14_robust"):
                if m == "g14_robust":
                    out = run_robust_adaptive_investigation(available_probes=menu, probe_costs=costs, max_probes=4, max_cost_units=9, now=NOW)
                    rep, used = out["report"], out["probed_kinds"]
                    rc_use = out["certifiable_root_causes"]
                else:
                    rep, used = g13_policy(menu, costs, m)
                    rc_use = rep.root_causes
                cost = sum(costs[k] for k in used)
                assert len(used) <= 4 and cost <= 9 and len(set(used)) == len(used)
                ok_v = int(_ok(rep, certified=rc_use))
                got_rc = {(r["service"], r["fault_class"]) for r in rc_use}
                fc = int((group == "shared" and bool(got_rc)) or (group == "partial_unavailable" and bool(got_rc - truth)))
                for g in ("all", group):
                    res[g][m].update(n=1, ok=ok_v, feasible=int(feas), cost=cost, fc=fc)
    return {g: {m: dict(c) for m, c in ms.items()} for g, ms in res.items()}


def run_calibration_xiv1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    out: dict[str, Any] = {}
    for fam in ("prevalence", "covariate", "intercept", "slope", "nonlinear"):
        by_n: dict[str, dict[str, list[float]]] = {str(nt): defaultdict(list) for nt in (0, 25, 50, 100, 200, 500)}
        for _ in range(24):
            slope = rng.uniform(0.65, 1.75)
            x = rng.normal(0.0, 1.8, 1000)
            y = rng.binomial(1, expit(slope * x))
            z = rng.normal(0.0, 1.8, 2525)
            logits = slope * z
            d = rng.choice([-1.0, 1.0])
            if fam == "prevalence":
                y = rng.binomial(1, 0.5, len(x))
                x = rng.normal(2.0 * y - 1.0, 1.25)
                ans = rng.binomial(1, 0.5 + d * 0.28, len(z))
                z = rng.normal(2.0 * ans - 1.0, 1.25)
            elif fam == "covariate":
                z += d * 1.25
                ans = rng.binomial(1, expit(slope * z))
            elif fam == "intercept":
                ans = rng.binomial(1, expit(logits + d * rng.uniform(0.7, 1.6)))
            elif fam == "slope":
                ans = rng.binomial(1, expit(logits * rng.choice([0.45, 1.85])))
            else:
                # Fresh nonlinear concept shift (mix of cosine wave + localized bump — disjoint from G13 sin!)
                ans = rng.binomial(1, expit(logits + d * (1.5 * np.cos(1.6 * z) + 0.8 * np.tanh(z))))
            tx, ty = z[525:], ans[525:].tolist()
            for nt in (0, 25, 50, 100, 200, 500):
                cal = fit_concept_shift_calibrator(x, y, z[:nt], ans[:nt])
                p = cal.predict_array(tx)
                if fam == "prevalence" and nt == 0:
                    p = np.asarray(adapt_prior_shift(p.tolist(), source_prior=float(y.mean()), target_probs=cal.predict_array(z[:225]).tolist()))
                m = compute_calibration_metrics(p.tolist(), ty)
                by_n[str(nt)]["g14_ece"].append(m["ece"])
                by_n[str(nt)]["g14_brier"].append(m["brier"])
                by_n[str(nt)]["g14_nll"].append(m["nll"])
                if nt >= 25:
                    pl = fit_platt(z[:nt].tolist(), ans[:nt].tolist())
                    mp = compute_calibration_metrics([pl.predict(float(v)) for v in tx], ty)
                    by_n[str(nt)]["platt_ece"].append(mp["ece"])
        out[fam] = {nt: {k: round(float(np.mean(vs)), 5) for k, vs in dmap.items()} for nt, dmap in by_n.items()}
        print(f"  [calibration_xiv1] {fam} n=0:{out[fam]['0']['g14_ece']:.4f} n=200:{out[fam]['200']['g14_ece']:.4f}(platt:{out[fam]['200']['platt_ece']:.4f}) n=500:{out[fam]['500']['g14_ece']:.4f}", flush=True)
    return out


def main() -> None:
    t0 = time.perf_counter()
    seeds = _load_seeds()
    res = {
        "protocol": "opsblaze-genesis-xiv-fresh-xiv1",
        "topology_xiv1": run_topology_xiv1(seeds["topology_xiv1"]),
        "adaptive_xiv1": run_adaptive_xiv1(seeds["adaptive_xiv1"]),
        "calibration_xiv1": run_calibration_xiv1(seeds["calibration_xiv1"]),
    }
    res["wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "suite_results_xiv1.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("DONE suite_results_xiv1.json in", res["wall_seconds"], "s", flush=True)
    print("ADAPTIVE_XIV1 ALL:", res["adaptive_xiv1"]["all"], flush=True)


if __name__ == "__main__":
    main()
