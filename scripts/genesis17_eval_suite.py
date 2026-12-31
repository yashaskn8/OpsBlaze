"""Genesis XVII fresh construction-disjoint frozen evaluation suite (xvii1).

Verifies all 7 SHA-256 seed commitments in docs/engineering/genesis_xvii/design.json.
1. `latent_precision_xvii1`: 3/4/5-node, two-factor, clean chain, DAG triangle (exact group & false-flag rates)
2. `topology_competing_xvii1`: 8 families, unseen arctan/softsign/lag-1 + AR(1) Student-t, competing-graph completeness & topo_only/full CPU ratios
3. `adaptive_oracles_xvii1`: 4-way feasibility intersections, 3 separate oracles (`O1_gt_mincost`, `O2_nonclairvoyant`, `O3_full_info`), matched multi-budget curves
4. `calibration_xvii1`: 5 shift regimes, random vs entropy vs deterministic quantile-stratified label acquisition
5. `rcaeval_synth_xvii1`: unseen 18-service architecture, metrics vs gated multimodal vs adaptive CV ens vs et_inv
6. `multilag_preserv_xvii1`: preservation check across lag-1/2/3/5/mixed/feedback/NaN/irregular/NL/null
7. `collective_preserv_xvii1`: preservation check across k=0,1,2,3,5 + shared latent controls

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
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

import numpy as np
from scipy.special import expit

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import _certify_root_causes, run_robust_adaptive_investigation
from backend.investigator.belief_investigator import run_belief_state_investigation
from backend.investigator.calibration import (
    adapt_prior_shift,
    compute_calibration_metrics,
    fit_concept_shift_calibrator,
)
from backend.investigator.domain_ranker import (
    extract_invariant_component_features,
    fit_adaptive_invariant_ensemble,
)
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.multimodal_fusion import fuse_multimodal_evidence
from backend.investigator.scm_solver import fit_scm_models, localize_scm
from backend.investigator.temporal_latent import discover_multilag_edges
from backend.investigator.topology_inference import infer_topology_hypotheses
from scripts.genesis12_eval_suite import NOW
from scripts.genesis13_acquisition import D, H, SENSORS, policy as g13_policy

CACHE = Path(".venv/g17")
DOC = Path("docs/engineering/genesis_xvii")


def _wilson_95(k: int, n: int) -> list[float]:
    if n <= 0:
        return [0.0, 0.0]
    z = 1.959963984540054
    p = k / n
    den = 1.0 + z * z / n
    ctr = (p + z * z / (2.0 * n)) / den
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / den
    return [round(max(0.0, ctr - half), 4), round(min(1.0, ctr + half), 4)]


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((DOC / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def _rec(kind: EvidenceSourceKind, svc: str, *, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, payload, availability], sort_keys=True, default=str)
    eid = "xvii-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,
        availability=availability, observed_at=NOW - timedelta(seconds=3), ingested_at=NOW, payload=payload,  # type: ignore[arg-type]
    )


def run_latent_precision_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_rep = 28
    out: dict[str, Any] = {}

    def _run(name: str, gen_fn: Any, *, is_null: bool = False, target_grp: set[int] | None = None) -> None:
        flagged = exact_grp = bidir = likely_lat = any_grp = 0
        for _ in range(n_rep):
            x, decl = gen_fn(rng)
            tp = infer_topology_hypotheses(x, None, decl)
            flagged += int(bool(tp.latent_factor_groups) or tp.normal_latent_eigen_excess > 0.15 or bool(tp.normal_confounded_pairs))
            any_grp += int(bool(tp.latent_factor_groups))
            bidir += int(bool(tp.bidirected_edges))
            if target_grp is not None and any(set(g["nodes"]) == target_grp for g in tp.latent_factor_groups):
                exact_grp += 1
            likely_lat += int(any(g["confounder_status"] == "LIKELY_LATENT_FACTOR" for g in tp.latent_factor_groups))
        out[name] = {
            "n": n_rep, "is_null": is_null,
            "flagged": flagged, "any_factor_group": any_grp,
            "exact_group_match": exact_grp, "exact_ci95": _wilson_95(exact_grp if not is_null else (n_rep - flagged), n_rep),
            "bidirected_emitted": bidir, "likely_latent_factor": likely_lat,
        }

    def _3node(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        u = r.normal(size=(360, 1))
        x = r.normal(size=(360, 6)) * 0.45
        for j in (0, 1, 2):
            x[:, j] += 1.45 * u[:, 0]
        x[:, 4] += 0.65 * x[:, 3]
        return x, []

    def _4node(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        u = r.normal(size=(360, 1))
        x = r.normal(size=(360, 7)) * 0.50
        for j in (0, 1, 2, 3):
            x[:, j] += 1.35 * u[:, 0]
        x[:, 5] += 0.65 * x[:, 4]
        return x, []

    def _5node(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        u = r.normal(size=(360, 1))
        x = r.normal(size=(360, 8)) * 0.50
        for j in (0, 1, 2, 3, 4):
            x[:, j] += 1.30 * u[:, 0]
        return x, []

    def _two_fac(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        u1, u2 = r.normal(size=(360, 1)), r.normal(size=(360, 1))
        x = r.normal(size=(360, 8)) * 0.45
        for j in (0, 1, 2, 3):
            x[:, j] += 1.35 * u1[:, 0]
        for j in (4, 5, 6, 7):
            x[:, j] += 1.35 * u2[:, 0]
        return x, []

    def _null_chain(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        x = r.normal(size=(360, 6))
        for u, v in ((0, 1), (1, 2), (2, 3), (3, 4)):
            x[:, v] += 0.70 * x[:, u]
        return x, [(0, 1), (1, 2), (2, 3), (3, 4)]

    def _null_tri(r: np.random.Generator) -> tuple[np.ndarray, list[tuple[int, int]]]:
        x = r.normal(size=(360, 6))
        x[:, 1] += r.uniform(0.5, 0.9) * r.choice([-1, 1]) * x[:, 0]
        x[:, 2] += r.uniform(0.5, 0.9) * r.choice([-1, 1]) * x[:, 0] + r.uniform(0.5, 0.9) * r.choice([-1, 1]) * x[:, 1]
        return x, [(0, 1), (0, 2), (1, 2)]

    _run("3node_confounder", _3node, target_grp={0, 1, 2})
    _run("4node_latent_factor", _4node, target_grp={0, 1, 2, 3})
    _run("5node_latent_factor", _5node, target_grp={0, 1, 2, 3, 4})
    _run("two_simult_4node", _two_fac, target_grp={0, 1, 2, 3})
    _run("null_clean_chain", _null_chain, is_null=True)
    _run("null_dag_triangle", _null_tri, is_null=True)
    print("  [latent_precision_xvii1]", {k: f"flg={v['flagged']}/{v['n']}(grp={v['exact_group_match']},bidir={v['bidirected_emitted']},lat={v['likely_latent_factor']})" for k, v in out.items()}, flush=True)
    return out


def _gen_topology_xvii1(rng: np.random.Generator, fam: str) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int]], list[tuple[int, int]], list[dict[str, Any]]]:
    d_true = 7 if fam == "hidden_intermediate" else int(rng.integers(6, 9))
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
    coeff = rng.uniform(0.50, 0.88, (d_true, d_true)) * rng.choice([-1.0, 1.0], (d_true, d_true))
    w = int(rng.choice([22, 30, 38]))
    serial = fam == "mixed_nonlinear"

    def draw(
        n: int, shift: np.ndarray | float = 0.0, latent: bool = False,
        _dt: int = d_true, _par: list[list[int]] = parents, _c: np.ndarray = coeff, _ser: bool = serial,
    ) -> np.ndarray:
        x = rng.standard_t(5.0, (n, _dt)) * 0.72 if _ser else rng.normal(size=(n, _dt))
        if _ser:
            for t in range(1, n):
                x[t] += 0.45 * x[t - 1]
        x += shift
        if latent:
            x += rng.normal(size=(n, 1)) * np.asarray(shift) * 0.30
        for j, ps in enumerate(_par):
            for i in ps:
                z = x[:, i]
                if fam == "mixed_nonlinear":
                    if (i + j) % 3 == 0:
                        z = np.arctan(z) * 1.5
                    elif (i + j) % 3 == 1:
                        z = 1.8 * z / (1.0 + np.abs(z))
                    else:
                        z = np.r_[0.0, z[:-1]]
                x[:, j] += _c[i, j] * z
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
            decl_edges = true_edges[::2]
        elif fam == "missing_75":
            decl_edges = true_edges[1::4]
        elif fam == "empty_graph":
            decl_edges = []
        elif fam == "wrong_spurious":
            cand = [(i, j) for i in range(d_true) for j in range(i + 1, d_true) if (i, j) not in true_edges]
            rng.shuffle(cand)
            decl_edges = list(true_edges) + cand[: min(3, len(cand))]
        elif fam == "reversed_edges":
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
        ("null", 0, False, False), ("single", 1, False, False), ("independent", 2, False, False),
        ("triple", 3, False, False), ("shared_constant", 2, True, False), ("shared_noisy", 2, True, True),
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


def run_topology_competing_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    fams = ("missing_50", "missing_75", "empty_graph", "wrong_spurious", "reversed_edges", "hidden_intermediate", "mixed_nonlinear", "clean_control")
    stats: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    gstats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cpu = {"g13": 0.0, "topo_only": 0.0, "g17_full": 0.0}
    comp_complete = comp_total = 0
    for fam in fams:
        for _ in range(18):
            fit, cal, decl, true_e, arms = _gen_topology_xvii1(rng, fam)
            scm = fit_scm_models(fit, decl)
            scm_ext = fit_scm_models(fit, decl, extended_bases=True)
            topo0 = infer_topology_hypotheses(fit, arms[1]["obs"], decl)
            tset, sset = set(true_e), set(topo0.selected_edges)
            gstats[fam]["true_edges"] += len(tset)
            gstats[fam]["sel_tp"] += len(sset & tset)
            gstats[fam]["sel_fp"] += len(sset - tset)
            for arm in arms:
                eff = set(arm["nodes"])
                t0 = time.process_time()
                r13 = localize_scm(fit, cal, arm["obs"], decl, fitted=scm, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True)
                cpu["g13"] += time.process_time() - t0
                t0 = time.process_time()
                infer_topology_hypotheses(fit, arm["obs"], decl)
                cpu["topo_only"] += time.process_time() - t0
                t0 = time.process_time()
                r17 = localize_scm(fit, cal, arm["obs"], decl, fitted=scm_ext, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True, discover_topology=True, extended_bases=True, empirical_restoration_gates=True)
                cpu["g17_full"] += time.process_time() - t0
                comp_total += 1
                if r17.topology_uncertainty and r17.topology_uncertainty.get("invariance_complete"):
                    comp_complete += 1
                for tag, r in (("g13", r13), ("g17", r17)):
                    for grp in ("all", fam):
                        s = stats[(grp, tag)]
                        s["n"] += 1
                        s["loc_exact"] += int(set(r.localized_nodes) == eff)
                        if arm["shared"]:
                            s["sh_n"] += 1
                            s["sh_obs_indep"] += int(r.independent_certified)
                        else:
                            s["id_n"] += 1
                            if len(r.localized_nodes) > 1:
                                req = {j: arm["lib"][j] for j in r.localized_nodes}
                                fol = localize_scm(
                                    fit, cal, arm["obs"], decl, fitted=(scm if tag == "g13" else scm_ext),
                                    mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True,
                                    partial_identification=True, isolation_windows=req,
                                    discover_topology=(tag == "g17"), extended_bases=(tag == "g17"),
                                    empirical_restoration_gates=(tag == "g17"),
                                )
                            else:
                                fol = r
                            s["cov"] += int(fol.identifiability_status == "IDENTIFIABLE")
                            s["unc"] += int(fol.identifiability_status == "IDENTIFIABLE" and set(fol.selected) == eff)
        print(f"  [topology_xvii1] {fam:20s}: g13={stats[(fam,'g13')]['loc_exact']}/108 g17={stats[(fam,'g17')]['loc_exact']}/108 edges={gstats[fam]['sel_tp']}/{gstats[fam]['true_edges']} fp={gstats[fam]['sel_fp']}", flush=True)
    return {
        "families": {f: {"g13": dict(stats[(f, "g13")]), "g17": dict(stats[(f, "g17")]), "graph": dict(gstats[f])} for f in ("all", *fams)},
        "g17_loc_ci95": _wilson_95(stats[("all", "g17")]["loc_exact"], stats[("all", "g17")]["n"]),
        "invariance_complete": f"{comp_complete}/{comp_total}",
        "cpu_seconds": {k: round(v, 2) for k, v in cpu.items()},
        "cpu_ratio_topo_only": round(cpu["topo_only"] / max(cpu["g13"], 1e-6), 2),
        "cpu_ratio_full": round(cpu["g17_full"] / max(cpu["g13"], 1e-6), 2),
    }


def run_adaptive_oracles_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    groups = ("mixed", "silent", "misleading", "shared", "single", "clean", "repeated", "false_negative_drop")
    cases = []
    for _ in range(56):
        keys = list(SENSORS)
        n_svc = rng.choice([5, 6, 7, 8])
        names = [f"svc-{rng.randrange(10**8)}" for _ in range(n_svc)]
        gw, a, b, c, healthy = names[0], names[1], names[2], names[3], names[4]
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
            cases.append((group, menu, costs, truth))

    curves: dict[str, Any] = {}
    for max_p, max_c in ((4, 8), (4, 10), (5, 10), (5, 14), (6, 28)):
        lbl = f"p{max_p}_c{max_c}"
        inter = Counter()
        orac = Counter()
        stats = defaultdict(Counter)
        for group, menu, costs, truth in cases:
            def _eval_sub(sub: tuple[EvidenceSourceKind, ...], _m: Any = menu, _g: str = group, _tr: Any = truth) -> bool:
                recs = [r for k in sub for r in _m[k]]
                rep = ce.analyze_operational_evidence(recs, now=NOW, detect_latent_confounders=True)
                rc, _, _ = _certify_root_causes(rep, recs, NOW)
                got = {(r["service"], r["fault_class"]) for r in rc}
                if _g == "shared":
                    return rep.decision == "ABSTAIN" and not rc
                if _g == "false_negative_drop":
                    return got == _tr
                return rep.decision != "ABSTAIN" and got == _tr

            gt_min = None
            for sz in range(min(len(SENSORS), max_p - 1) + 1):
                for ks_sub in itertools.combinations(SENSORS, sz):
                    sub = (H,) if group == "clean" else (H, D, *ks_sub)
                    cc = sum(costs[k] for k in sub)
                    if len(sub) <= max_p and cc <= max_c and _eval_sub(sub):
                        if gt_min is None or cc < gt_min:
                            gt_min = cc
            gt_feas = gt_min is not None
            o3_ok = int(_eval_sub(tuple(menu)))
            orac.update(n=1, o1_gt_feas=int(gt_feas), o1_mincost=(gt_min or 0), o3_full=o3_ok)

            # Oracle 2 (non-clairvoyant cheapest 2 sensors on silent cases only, zero label peeking)
            if group == "silent" and max_p >= 4:
                rem_b = max_c - costs[H] - costs[D]
                if rem_b >= 0:
                    bp = max(
                        (tuple(s) for sz in range(min(len(SENSORS), max_p - 2) + 1) for s in itertools.combinations(SENSORS, sz) if sum(costs[k] for k in s) <= rem_b),
                        key=lambda s: (len(s), -sum(costs[k] for k in s), s),
                    )
                    orac.update(o2_silent_n=1, o2_silent_ok=int(_eval_sub((H, D, *bp))))

            for tag, fn in (("fixed", None), ("g15_robust", run_robust_adaptive_investigation), ("g17_belief", run_belief_state_investigation)):
                if fn is None:
                    if lbl != "p4_c10":
                        continue
                    rep, used = g13_policy(menu, costs, "fixed")
                    rc_u, _, st_u = _certify_root_causes(rep, [r for k in used for r in menu[k]], NOW)
                    cost_u = sum(costs[k] for k in used)
                else:
                    out = fn(available_probes=menu, probe_costs=costs, max_probes=max_p, max_cost_units=max_c, now=NOW)
                    rep, rc_u, st_u, cost_u = out["report"], out["certifiable_root_causes"], out["certification_status"], out["probe_cost_units"]
                got = {(r["service"], r["fault_class"]) for r in rc_u}
                ok = int((rep.decision == "ABSTAIN" and not rc_u) if group == "shared" else ((got == truth) if group == "false_negative_drop" else (rep.decision != "ABSTAIN" and got == truth)))
                fc = int((group == "shared" and bool(got)) or (group != "shared" and bool(got - truth)))
                stats[tag].update(n=1, ok=ok, cost=cost_u, fc=fc, feas_solved=int(gt_feas and ok))
                if tag == "g17_belief":
                    if gt_feas:
                        inter["feas_solved" if ok else "feas_missed"] += 1
                    else:
                        bkt = "infeas_fc" if fc else ("infeas_abstained" if st_u in {"ABSTAINED", "TENTATIVE_UNCORROBORATED"} else "infeas_partial")
                        inter[bkt] += 1
        curves[lbl] = {"oracles": dict(orac), "policies": {k: dict(v) for k, v in stats.items()}, "g17_intersections": dict(inter)}
        print(f"  [adaptive_oracles_xvii1] {lbl}: O1={orac['o1_gt_feas']}/448 O3={orac['o3_full']}/448 g15={stats['g15_robust']['ok']} g17={stats['g17_belief']['ok']}(fc={stats['g17_belief']['fc']},c={stats['g17_belief']['cost']})", flush=True)
    return curves


def run_calibration_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    out: dict[str, Any] = {}
    for fam in ("prevalence", "covariate", "intercept", "slope", "nonlinear"):
        by_n: dict[str, dict[str, list[float]]] = {str(nt): defaultdict(list) for nt in (0, 50, 100, 200, 500)}
        for _ in range(20):
            slope = rng.uniform(0.70, 1.70)
            x = rng.normal(0.0, 1.8, 1000)
            y = rng.binomial(1, expit(slope * x))
            z = rng.normal(0.0, 1.8, 2525)
            logits = slope * z
            d = rng.choice([-1.0, 1.0])
            if fam == "prevalence":
                y = rng.binomial(1, 0.5, len(x)); x = rng.normal(2.0 * y - 1.0, 1.25)
                ans = rng.binomial(1, 0.5 + d * 0.28, len(z)); z = rng.normal(2.0 * ans - 1.0, 1.25)
            elif fam == "covariate":
                z += d * 1.35; ans = rng.binomial(1, expit(slope * z))
            elif fam == "intercept":
                ans = rng.binomial(1, expit(logits + d * rng.uniform(0.8, 1.7)))
            elif fam == "slope":
                ans = rng.binomial(1, expit(logits * rng.choice([0.40, 1.95])))
            else:
                ans = rng.binomial(1, expit(logits + d * (1.4 * np.tanh(1.5 * z) + 1.2 * np.sin(2.2 * z))))
            pool_z, pool_y = z[:525], ans[:525]
            tx, ty = z[525:], ans[525:].tolist()
            ty_arr = np.asarray(ty, dtype=int)
            src_cal = fit_concept_shift_calibrator(x, y, np.array([], dtype=float), np.array([], dtype=int))
            p0 = src_cal.predict_array(pool_z)
            ent = -(p0 * np.log(np.clip(p0, 1e-6, 1.0)) + (1 - p0) * np.log(np.clip(1 - p0, 1e-6, 1.0)))
            q_ord = np.argsort(pool_z)
            for nt in (0, 50, 100, 200, 500):
                cr = fit_concept_shift_calibrator(x, y, pool_z[:nt], pool_y[:nt])
                pr = cr.predict_array(tx)
                if fam == "prevalence" and nt == 0:
                    pr = np.asarray(adapt_prior_shift(pr.tolist(), source_prior=float(y.mean()), target_probs=src_cal.predict_array(z[:225]).tolist()))
                by_n[str(nt)]["ece_random"].append(compute_calibration_metrics(pr.tolist(), ty)["ece"])
                if nt >= 50:
                    pc = cr.predict_array(pool_z[:nt])
                    nc = np.where(pool_y[:nt] == 1, 1.0 - pc, pc)
                    q = float(np.quantile(nc, min(1.0, math.ceil((nt + 1) * 0.90) / nt)))
                    by_n[str(nt)]["conformal_cov_90"].append(float(np.mean(np.where(ty_arr == 1, 1.0 - pr <= q, pr <= q))))
                    iu = np.argsort(-ent)[:nt]
                    cu = fit_concept_shift_calibrator(x, y, pool_z[iu], pool_y[iu])
                    by_n[str(nt)]["ece_entropy_active"].append(compute_calibration_metrics(cu.predict_array(tx).tolist(), ty)["ece"])
                    ps_idx = q_ord[np.linspace(0, len(q_ord) - 1, nt, dtype=int)]
                    cs = fit_concept_shift_calibrator(x, y, pool_z[ps_idx], pool_y[ps_idx])
                    by_n[str(nt)]["ece_quantile_strat"].append(compute_calibration_metrics(cs.predict_array(tx).tolist(), ty)["ece"])
        out[fam] = {nt: {k: round(float(np.mean(vs)), 5) for k, vs in dm.items() if vs} for nt, dm in by_n.items()}
        print(f"  [calibration_xvii1] {fam:10s} n=200 r={out[fam]['200']['ece_random']:.4f} e={out[fam]['200']['ece_entropy_active']:.4f} q={out[fam]['200']['ece_quantile_strat']:.4f} | n=500 r={out[fam]['500']['ece_random']:.4f} q={out[fam]['500']['ece_quantile_strat']:.4f}", flush=True)
    return out


def run_rcaeval_synth_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    def _gen(n_svc: int, n_inc: int, tag: str, mix: str) -> list[dict[str, Any]]:
        rows = []
        for ii in range(n_inc):
            svcs = [f"{tag}_s{j}" for j in range(n_svc)]
            truth = svcs[int(rng.integers(n_svc))]
            is_code = (mix == "code") or (mix == "mixed" and ii % 2 == 0)
            wins = {}; ms = {}; lnov = {}; tself = {}
            for s in svcs:
                pa, pb = rng.normal(15.0, 2.0, 30), rng.normal(40.0, 4.0, 30)
                if s == truth:
                    qa = rng.normal(16.8 if is_code else 34.0, 2.5, 15)
                    qb = rng.normal(47.0 if is_code else 85.0, 8.0, 15)
                    lnov[s] = float(rng.uniform(2.2, 5.0) if is_code else rng.uniform(0.0, 0.7))
                    tself[s] = float(rng.uniform(2.0, 5.5) if is_code else rng.uniform(4.5, 9.0))
                else:
                    sym = rng.random() < 0.25
                    qa = rng.normal(19.0 if sym else 15.0, 2.2, 15)
                    qb = rng.normal(54.0 if sym else 40.0, 6.0, 15)
                    lnov[s] = float(rng.uniform(0.0, 0.9))
                    tself[s] = float(rng.uniform(0.0, 1.8))
                wins[(s, "m_a")] = (pa, qa); wins[(s, "m_b")] = (pb, qb)
                ms[s] = float(abs(np.mean(qa) - np.mean(pa)) / max(np.std(pa), 0.1))
            rows.append({"id": f"{tag}-{ii}", "grp": tag, "truth": truth, "svcs": svcs, "m": ms, "lnov": lnov, "tself": tself, "inv": extract_invariant_component_features(wins, include_semantic_families=False)})
        return rows
    tr = _gen(9, 60, "srcA", "infra") + _gen(11, 60, "srcB", "mixed")
    te = _gen(18, 100, "tgtD_unseen", "mixed")
    ens = fit_adaptive_invariant_ensemble([(x["inv"], x["truth"], x["grp"]) for x in tr], incident_ids=[x["id"] for x in tr], include_linear=True, n_jobs=2, seed=17)
    preds = ens.predict_batch([x["inv"] for x in te])
    truths = [x["truth"] for x in te]
    et_ord = [[sorted(x["inv"])[i] for i in np.argsort(-ens.et_inv.predict_proba(np.stack([x["inv"][s] for s in sorted(x["inv"])]).astype(np.float32))[:, 1], kind="mergesort")] for x in te]
    m_only = [sorted(x["svcs"], key=lambda s: (-x["m"][s], s)) for x in te]
    mm_g = [fuse_multimodal_evidence(x["svcs"], metric_scores=x["m"], trace_self_lat_z=x["tself"], log_novel_score=x["lnov"], log_metric_gap_gate=1.5)[0] for x in te]
    out = {
        "n_test": len(te),
        "metrics_only_top1": sum(o[:1] == [y] for o, y in zip(m_only, truths)),
        "multimodal_snr_gated_top1": sum(o[:1] == [y] for o, y in zip(mm_g, truths)),
        "adaptive_cv_ens_top1": sum(p.order[:1] == [y] for p, y in zip(preds, truths)),
        "standalone_et_inv_top1": sum(o[:1] == [y] for o, y in zip(et_ord, truths)),
    }
    print("  [rcaeval_synth_xvii1]", out, flush=True)
    return out


def run_multilag_preserv_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_rep = 24
    out: dict[str, Any] = {}
    def _eval(name: str, gen_fn: Any, target: list[tuple[int, int]], *, use_ts: bool = False, check_nl: bool = False, is_fb: bool = False) -> None:
        hit = fp = fb_ok = 0
        for _ in range(n_rep):
            d = gen_fn(rng)
            if use_ts:
                x, ts = d
                ml = discover_multilag_edges(x, max_lag=6, timestamps=ts, check_nonlinear=check_nl)
            else:
                x = d
                ml = discover_multilag_edges(x, max_lag=6, check_nonlinear=check_nl)
            found = set(ml.lagged_edges) | set(ml.feedback_pairs) | {(b, a) for a, b in ml.feedback_pairs}
            hit += int(all(e in found for e in target))
            if is_fb:
                fb_ok += int((0, 1) in ml.feedback_pairs)
            allowed = set(target) | ({(b, a) for a, b in target} if is_fb else set())
            fp += len(set(ml.lagged_edges) - allowed)
        out[name] = {"n": n_rep, "hit": hit, "fb_ok": fb_ok, "fp": fp}
    def _l1(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(340, 6))
        for t in range(1, 340):
            x[t, 0] += 0.45 * x[t - 1, 0]; x[t, 1] += 0.45 * x[t - 1, 1] + 0.68 * x[t - 1, 0]
        return x
    def _l2(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(340, 6))
        for t in range(2, 340):
            x[t, 1] += 0.72 * x[t - 2, 0]; x[t, 4] += 0.62 * x[t, 3]
        return x
    def _l3(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(340, 7))
        for t in range(3, 340):
            x[t, 2] += 0.68 * x[t - 3, 0]
        return x
    def _l5(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(360, 6))
        for t in range(5, 360):
            x[t, 3] += 0.66 * x[t - 5, 1]
        return x
    def _mix(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(360, 7))
        for t in range(4, 360):
            x[t, 1] += 0.65 * x[t - 1, 0]; x[t, 2] += 0.65 * x[t - 2, 1]; x[t, 5] += 0.66 * x[t - 4, 4]
        return x
    def _fb(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(340, 6))
        for t in range(1, 340):
            x[t, 0] += 0.38 * x[t - 1, 0] + 0.46 * x[t - 1, 1]; x[t, 1] += 0.38 * x[t - 1, 1] + 0.46 * x[t - 1, 0]
        return x
    def _nan(r: np.random.Generator) -> np.ndarray:
        x = _l2(r).copy(); x[r.random(x.shape) < 0.10] = np.nan; return x
    def _nl(r: np.random.Generator) -> np.ndarray:
        x = r.normal(size=(340, 5))
        for t in range(2, 340):
            x[t, 2] += 0.58 * (x[t - 2, 0] ** 2 - 1.0)
        return x
    def _ir(r: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
        n = 380; x = r.normal(size=(n, 5))
        for t in range(2, n):
            x[t, 1] += 0.72 * x[t - 2, 0]
        ts = np.arange(n, dtype=float) * 10.0 + r.uniform(-1.5, 1.5, n)
        keep = np.sort(r.choice(n, size=325, replace=False))
        return x[keep], ts[keep]
    _eval("lag1", _l1, [(0, 1)]); _eval("lag2", _l2, [(0, 1)]); _eval("lag3", _l3, [(0, 2)])
    _eval("lag5", _l5, [(1, 3)]); _eval("mixed_1_2_4", _mix, [(0, 1), (1, 2), (4, 5)])
    _eval("feedback", _fb, [(0, 1)], is_fb=True); _eval("lag2_missing_10pct", _nan, [(0, 1)])
    _eval("lag2_nonlinear_sq", _nl, [(0, 2)], check_nl=True); _eval("lag2_irregular_ts", _ir, [(0, 1)], use_ts=True)
    _eval("null_iid", lambda r: r.normal(size=(340, 6)), [])
    print("  [multilag_preserv_xvii1]", sum(v["hit"] for v in out.values()), "/", sum(v["n"] for v in out.values()), "fp=", sum(v["fp"] for v in out.values()), flush=True)
    return out


def run_collective_preserv_xvii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    out: dict[str, dict[str, Any]] = {}
    for arm_name, k_faults, shared in (
        ("null_k0", 0, False), ("single_k1", 1, False), ("dual_k2", 2, False),
        ("triple_k3", 3, False), ("quintuple_k5", 5, False),
        ("shared_const_k2", 2, True), ("shared_noisy_k3", 3, True),
    ):
        exact = tp = fp = fn = sh_cert = n = 0
        for _ in range(28):
            d = 10
            parents = [rng.choice(j, size=min(j, int(rng.integers(0, 2))), replace=False).tolist() for j in range(d)]
            edges = [(int(i), j) for j, ps in enumerate(parents) for i in ps]
            coeff = rng.uniform(0.45, 0.80, (d, d)) * rng.choice([-1.0, 1.0], (d, d))
            noisy = "noisy" in arm_name
            def draw(nn: int, shift: np.ndarray | float = 0.0, lat: bool = False, _d: int = d, _p: list[list[int]] = parents, _c: np.ndarray = coeff) -> np.ndarray:
                x = rng.normal(size=(nn, _d)) + shift
                if lat:
                    x += rng.normal(size=(nn, 1)) * np.asarray(shift) * 0.30
                for j, ps in enumerate(_p):
                    for i in ps:
                        x[:, j] += _c[i, j] * x[:, i]
                return x
            fit = draw(320); cal = np.stack([draw(32) for _ in range(39)])
            chosen = sorted(int(v) for v in rng.choice(d, k_faults, replace=False)) if k_faults > 0 else []
            eff = np.zeros(d)
            if chosen:
                eff[chosen] = rng.uniform(2.8, 4.0, len(chosen)) * rng.choice([-1.0, 1.0], len(chosen))
            obs = draw(32, eff, noisy and shared)
            scm = fit_scm_models(fit, edges)
            r = localize_scm(fit, cal, obs, edges, fitted=scm, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True, partial_identification=True, empirical_restoration_gates=True)
            got, tru = set(r.localized_nodes), set(chosen)
            exact += int(got == tru); tp += len(got & tru); fp += len(got - tru); fn += len(tru - got)
            if shared:
                sh_cert += int(r.independent_certified)
            n += 1
        prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else (1.0 if k_faults == 0 and fp == 0 else 0.0)
        out[arm_name] = {"n": n, "exact_set": exact, "precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4), "shared_false_cert": sh_cert}
    print("  [collective_preserv_xvii1]", sum(v["exact_set"] for v in out.values()), "/", sum(v["n"] for v in out.values()), "fc=", sum(v["shared_false_cert"] for v in out.values()), flush=True)
    return out


def main() -> None:
    t0 = time.perf_counter()
    seeds = _load_seeds()
    res = {
        "protocol": "opsblaze-genesis-xvii-fresh-xvii1",
        "latent_precision_xvii1": run_latent_precision_xvii1(seeds["latent_precision_xvii1"]),
        "topology_competing_xvii1": run_topology_competing_xvii1(seeds["topology_competing_xvii1"]),
        "adaptive_oracles_xvii1": run_adaptive_oracles_xvii1(seeds["adaptive_oracles_xvii1"]),
        "calibration_xvii1": run_calibration_xvii1(seeds["calibration_xvii1"]),
        "rcaeval_synth_xvii1": run_rcaeval_synth_xvii1(seeds["rcaeval_synth_xvii1"]),
        "multilag_preserv_xvii1": run_multilag_preserv_xvii1(seeds["multilag_preserv_xvii1"]),
        "collective_preserv_xvii1": run_collective_preserv_xvii1(seeds["collective_preserv_xvii1"]),
    }
    res["wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "suite_results_xvii1.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (DOC / "suite_results_xvii1.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("DONE suite_results_xvii1.json in", res["wall_seconds"], "s", flush=True)


if __name__ == "__main__":
    main()
