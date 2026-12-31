"""Genesis XI frozen weakest-link evaluation suite (construction-disjoint xi1).

Verifies all SHA-256 seed commitments in docs/engineering/genesis_xi/design.json.
Single-agent procedural isolation disclosed: NOT equivalent to external custody.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from backend.investigator import causal_engine as ce
from backend.investigator.calibration import (
    adapt_prior_shift,
    compute_calibration_metrics,
    fit_beta,
    fit_calibration_ensemble,
    fit_platt,
    fit_shift_aware_beta,
    fit_shift_aware_venn_abers,
    fit_venn_abers,
)
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.latent_discovery import discover_latent_pag
from backend.investigator.scm_solver import fit_scm_models, localize_scm, score_scm_block
from scripts import genesis3_mechanism as g3
from scripts import genesis4_causal as g4

CACHE = Path(".venv/g11")
ROOT = Path("docs/engineering/genesis_xi")
NOW = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def _wilson_95(k: int, n: int) -> list[float | None]:
    if n <= 0:
        return [None, None]
    z = 1.959963984540054
    p = k / n
    den = 1.0 + z * z / n
    ctr = (p + z * z / (2.0 * n)) / den
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / den
    return [round(max(0.0, ctr - half), 4), round(min(1.0, ctr + half), 4)]


def _sim_xi(
    rng: np.random.Generator,
    family: str,
    weights: np.ndarray,
    edges: list[tuple[int, int]],
    n_rows: int,
    interventions: tuple[int, ...],
    *,
    latent_pair: tuple[int, int] | None = None,
    mag_range: tuple[float, float] = (2.6, 3.8),
    weight_drift: float = 0.0,
    hetero: bool = False,
) -> np.ndarray:
    d = weights.shape[0]
    w_eff = weights * (1.0 + rng.uniform(-weight_drift, weight_drift, size=weights.shape)) if weight_drift else weights
    parents: list[list[int]] = [[] for _ in range(d)]
    for u, v in edges:
        parents[v].append(u)
    phi = 0.55 if family in ("heavy_tail_ar", "heavy_tail_t3_ar", "unseen_atan_ar") else 0.0
    if family == "heavy_tail_t3_ar":
        noise = rng.standard_t(df=3.0, size=(n_rows, d)) * 0.55
    elif family == "heavy_tail_ar":
        noise = rng.standard_t(df=4.0, size=(n_rows, d)) * 0.60
    elif family == "laplace_noise":
        noise = rng.laplace(0.0, 0.50, size=(n_rows, d))
    elif family == "contam_mixture":
        base = rng.normal(0.0, 0.55, size=(n_rows, d))
        spikes = rng.normal(0.0, 3.5, size=(n_rows, d))
        mask = rng.uniform(0.0, 1.0, size=(n_rows, d)) < 0.06
        noise = np.where(mask, spikes, base)
    else:
        noise = rng.normal(0.0, 0.65, size=(n_rows, d))
    if phi:
        for t in range(1, n_rows):
            noise[t] += phi * noise[t - 1]
    if hetero:
        noise *= (0.7 + 0.6 * np.abs(np.sin(np.linspace(0.0, 3.0, n_rows))))[:, None]
    for idx in interventions:
        noise[:, idx] += rng.uniform(*mag_range) * rng.choice([-1.0, 1.0])
    if latent_pair is not None:
        z = rng.normal(2.8, 0.85, size=n_rows)
        for idx in latent_pair:
            noise[:, idx] += z

    x = np.zeros((n_rows, d), dtype=float)
    for t in range(n_rows):
        for j in range(d):
            val = noise[t, j]
            for p in parents[j]:
                if family == "nonlinear_tanh":
                    val += w_eff[p, j] * np.tanh(x[t, p])
                elif family == "unseen_atan_ar":
                    val += w_eff[p, j] * np.arctan(x[t, p])
                elif family == "lagged_linear" and t > 0:
                    val += 0.6 * w_eff[p, j] * x[t, p] + 0.4 * w_eff[p, j] * x[t - 1, p]
                else:
                    val += w_eff[p, j] * x[t, p]
            x[t, j] = np.clip(val, -40.0, 40.0)
    return x


def run_scm_xi(seed_hex: str, *, mode_kind: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    if mode_kind == "mech_xi1":
        families = ("linear_dag", "lagged_linear", "nonlinear_tanh", "heavy_tail_ar", "latent_confounded", "dense_diamond")
        n_sys = 32
    elif mode_kind == "stress_xi1":
        families = ("extreme_10sd", "triple_root", "weight_drift", "heavy_tail_t3_ar", "contam_mixture")
        n_sys = 24
    else:  # disjoint_scm_xi1 — genuinely distinct topologies & noise/nonlinear shapes!
        families = ("laplace_noise", "unseen_atan_ar", "hetero_merge", "weak_dual")
        n_sys = 24

    methods = ("g3_max", "g4_sparse", "g9_gls_hard", "g10_bma_conf02", "g11_student_t_raw", "g11_student_t_sup")
    stats = {
        m: {f: {"n": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0, "fnull": 0, "nn": 0, "lat": 0, "ln": 0, "lat_cert_fp": 0} for f in families}
        for m in methods
    }
    cpu_s = dict.fromkeys(methods, 0.0)
    for family in families:
        for _ in range(n_sys):
            d = 7 if family == "hetero_merge" else 6
            if family == "dense_diamond":
                edges = [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (4, 5)]
            elif family == "hetero_merge":
                edges = [(0, 2), (1, 2), (2, 3), (3, 4), (3, 5), (5, 6)]
            elif mode_kind == "disjoint_scm_xi1":
                edges = [(0, 1), (0, 2), (1, 4), (2, 3), (3, 5)]
            else:
                edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            weights = rng.uniform(0.45, 0.90, size=(d, d)) * rng.choice([-1.0, 1.0], size=(d, d))
            base_fam = (
                "linear_dag" if family in ("extreme_10sd", "triple_root", "weight_drift", "hetero_merge", "weak_dual")
                else family
            )
            hetero = family == "hetero_merge"
            fit = _sim_xi(rng, base_fam, weights, edges, 240, (), hetero=hetero)
            cal = np.stack([_sim_xi(rng, base_fam, weights, edges, 24, (), hetero=hetero) for _ in range(39)])

            tf = time.process_time()
            scm = fit_scm_models(fit, edges)
            c_hard = np.stack([score_scm_block(scm, cal[k], mode="gls_hard")[0] for k in range(39)])
            c_bma = np.stack([score_scm_block(scm, cal[k], mode="bma_conformal")[0] for k in range(39)])
            c_st = np.stack([score_scm_block(scm, cal[k], mode="bma_student_t")[0] for k in range(39)])
            fit_dt = (time.process_time() - tf) / 4.0
            for bm in ("g9_gls_hard", "g10_bma_conf02", "g11_student_t_raw", "g11_student_t_sup"):
                cpu_s[bm] += fit_dt

            if mode_kind == "stress_xi1":
                arms: list[tuple[tuple[int, ...], tuple[int, int] | None]] = [
                    ((), None), ((0,), None), ((0, 3), None), ((0, 2, 4), None), ((1, 3, 5), None), ((2, 5), None),
                ]
                mag_r = (6.0, 8.0) if family == "extreme_10sd" else (2.8, 4.0)
                w_drift = 0.08 if family == "weight_drift" else 0.0
            else:
                arms = [
                    ((), None), ((0,), None), ((3,), None), ((0, 3), None), ((1, 4), None),
                    ((), (2, 5)) if family == "latent_confounded" else ((2, 5), None),
                ]
                mag_r = (1.8, 2.3) if family == "weak_dual" else (2.6, 3.8)
                w_drift = 0.0

            for truth_nodes, lat_pair in arms:
                obs = _sim_xi(
                    rng, base_fam, weights, edges, 24, truth_nodes,
                    latent_pair=lat_pair, mag_range=mag_r, weight_drift=w_drift, hetero=hetero,
                )
                truth = set(truth_nodes)
                for m in methods:
                    t0 = time.process_time()
                    lat_flag = False
                    if m == "g3_max":
                        pred = set(g3.localize(fit, cal, obs, (edges,)).selected)
                    elif m == "g4_sparse":
                        r4 = g4.localize(fit, cal, obs, (edges,))
                        pred = set(r4.selected)
                        lat_flag = bool(r4.shared_driver_possible)
                    elif m == "g9_gls_hard":
                        res = localize_scm(fit, cal, obs, edges, mode="gls_hard", alpha=0.05, fitted=scm, cal_scores_cached=c_hard)
                        pred = set(res.selected); lat_flag = bool(res.shared_driver_possible)
                    elif m == "g10_bma_conf02":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_conformal", alpha=0.025, fitted=scm, cal_scores_cached=c_bma)
                        pred = set(res.selected); lat_flag = bool(res.shared_driver_possible)
                    elif m == "g11_student_t_raw":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, fitted=scm, cal_scores_cached=c_st, suppress_confounded_roots=False)
                        pred = set(res.selected); lat_flag = bool(res.shared_driver_possible)
                    else:
                        res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, fitted=scm, cal_scores_cached=c_st, suppress_confounded_roots=True)
                        pred = set(res.selected); lat_flag = bool(res.shared_driver_possible)
                    cpu_s[m] += time.process_time() - t0

                    st = stats[m][family]
                    st["n"] += 1
                    if lat_pair is not None:
                        st["ln"] += 1
                        st["lat"] += int(lat_flag)
                        st["lat_cert_fp"] += int(bool(pred))
                        st["exact"] += int((not pred) and lat_flag)
                    else:
                        st["exact"] += int(pred == truth)
                        st["tp"] += len(pred & truth)
                        st["fp"] += len(pred - truth)
                        st["fn"] += len(truth - pred)
                        if not truth:
                            st["nn"] += 1
                            st["fnull"] += int(bool(pred))

    summary: dict[str, Any] = {}
    for m in methods:
        tot_n = sum(s["n"] for s in stats[m].values())
        tot_e = sum(s["exact"] for s in stats[m].values())
        tp = sum(s["tp"] for s in stats[m].values())
        fp = sum(s["fp"] for s in stats[m].values())
        fn = sum(s["fn"] for s in stats[m].values())
        fnull = sum(s["fnull"] for s in stats[m].values())
        nn = sum(s["nn"] for s in stats[m].values())
        lat = sum(s["lat"] for s in stats[m].values())
        ln = sum(s["ln"] for s in stats[m].values())
        lcf = sum(s["lat_cert_fp"] for s in stats[m].values())
        summary[m] = {
            "overall": {
                "n": tot_n, "exact": tot_e, "exact_rate": round(tot_e / tot_n, 4),
                "exact_ci95": _wilson_95(tot_e, tot_n),
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
                "false_null": fnull, "null_n": nn,
                "latent_hits": lat, "latent_n": ln, "latent_cert_fp": lcf,
                "cpu_seconds": round(cpu_s[m], 3),
            },
            "by_family": stats[m],
        }
    return {"kind": mode_kind, "total_trials": len(families) * n_sys * 6, "summary": summary}


def run_latent_xi1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_trials = 40
    syn = nonlin = delayed = double_lat = mild = null_ok = 0
    for _ in range(n_trials):
        n = 400
        # 1. Sync linear latent
        u = rng.normal(0, 1, n)
        p1 = discover_latent_pag(
            np.column_stack([u + rng.normal(0, 0.35, n), u + rng.normal(0, 0.35, n), rng.normal(0, 1, n)]),
            ["x", "y", "w"],
            known_residuals=np.column_stack([u + rng.normal(0, 0.25, n), u + rng.normal(0, 0.25, n), rng.normal(0, 0.5, n)]),
        )
        syn += int(("x", "y") in p1.bidirected_latent_edges and not any("w" in e for e in p1.bidirected_latent_edges))
        # 2. Monotone nonlinear latent
        u2 = rng.normal(0, 1.2, n)
        rx = np.tanh(u2) + rng.normal(0, 0.2, n)
        ry = np.sign(u2) * (np.abs(u2) ** 2.2) + rng.normal(0, 0.2, n)
        rw = rng.normal(0, 0.5, n)
        p2 = discover_latent_pag(np.column_stack([rx, ry, rw]), ["x", "y", "w"], known_residuals=np.column_stack([rx, ry, rw]))
        nonlin += int(("x", "y") in p2.bidirected_latent_edges and not any("w" in e for e in p2.bidirected_latent_edges))
        # 3. Time-delayed lag-1 latent
        u3 = rng.normal(0, 1, n)
        dx = u3 + rng.normal(0, 0.3, n)
        dy = np.concatenate([[0.0], u3[:-1]]) + rng.normal(0, 0.3, n)
        dw = rng.normal(0, 0.5, n)
        p3 = discover_latent_pag(np.column_stack([dx, dy, dw]), ["x", "y", "w"], known_residuals=np.column_stack([dx, dy, dw]), max_lag=2)
        delayed += int(any(e[:2] == ("x", "y") and abs(e[2]) == 1 for e in p3.delayed_latent_edges))
        # 4. Double simultaneous latent confounders: U1 -> (a, b), U2 -> (c, d)
        ua = rng.normal(0, 1, n); ub = rng.normal(0, 1, n)
        mat4 = np.column_stack([ua + rng.normal(0, 0.3, n), ua + rng.normal(0, 0.3, n), ub + rng.normal(0, 0.3, n), ub + rng.normal(0, 0.3, n)])
        p4 = discover_latent_pag(mat4, ["a", "b", "c", "d"], known_residuals=mat4)
        double_lat += int({("a", "b"), ("c", "d")}.issubset(set(p4.bidirected_latent_edges)) and ("a", "c") not in p4.bidirected_latent_edges)
        # 5. Mild 0.35 latent
        u5 = rng.normal(0, 0.62, n)
        mx = u5 + rng.normal(0, 0.85, n); my = u5 + rng.normal(0, 0.85, n); mw = rng.normal(0, 1, n)
        p5 = discover_latent_pag(np.column_stack([mx, my, mw]), ["x", "y", "w"], known_residuals=np.column_stack([mx, my, mw]))
        mild += int(("x", "y") in p5.bidirected_latent_edges)
        # 6. Null independent control
        ni = rng.normal(0, 1, (n, 3))
        p6 = discover_latent_pag(ni, ["x", "y", "w"], known_residuals=ni)
        null_ok += int(not p6.bidirected_latent_edges and not p6.delayed_latent_edges)

    return {
        "n_per_type": n_trials,
        "sync_linear": f"{syn}/{n_trials}",
        "nonlinear_monotone": f"{nonlin}/{n_trials}",
        "time_delayed_lag1": f"{delayed}/{n_trials}",
        "double_simultaneous_latent": f"{double_lat}/{n_trials}",
        "mild_035": f"{mild}/{n_trials}",
        "null_clean": f"{null_ok}/{n_trials}",
        "null_false_latents": n_trials - null_ok,
    }


def _rec(kind: EvidenceSourceKind, svc: str, *, age: int = 3, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, age, payload, availability], sort_keys=True, default=str)
    eid = "xi-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,
        availability=availability,  # type: ignore[arg-type]
        observed_at=NOW - timedelta(seconds=age), ingested_at=NOW, payload=payload,
    )


def run_adaptive_het_xi1(seed_hex: str) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    H: EvidenceSourceKind = "service_health"
    D: EvidenceSourceKind = "service_dependencies"
    P: EvidenceSourceKind = "postgresql_observation"
    Q: EvidenceSourceKind = "resource_queue_metrics"
    C: EvidenceSourceKind = "deployment_config_change"
    L: EvidenceSourceKind = "application_logs"
    custom_costs: dict[EvidenceSourceKind, int] = {H: 1, D: 1, C: 1, Q: 2, L: 2, P: 4}
    cases = []
    for _ in range(40):
        gw, s1, s2, s3, db, ok = [f"x-{rng.randint(1000, 9999)}-{j}" for j in range(6)]
        for label, faults, abst in (
            ("dual_cfg_queue", [(s1, "configuration_mismatch", C, {"config_mismatch": True}), (s2, "resource_pressure", Q, {"saturated": True})], False),
            ("dual_db_dns", [(db, "database_contention", P, {"reachable": True, "ungranted_locks": 7}), (s3, "dns_failure", L, {"total_lines": 100, "error_count": 20, "error_ratio": 0.2, "error_categories": {"dns_servfail": 20}})], False),
            ("dual_db_cfg", [(db, "database_contention", P, {"reachable": True, "ungranted_locks": 5}), (s1, "configuration_mismatch", C, {"config_mismatch": True})], False),
            ("healthy_null", [], False),
            ("unobs_shared", [], True),
        ):
            menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {k: [] for k in (H, D, P, Q, C, L)}
            truth: set[tuple[str, str]] = set()
            if label == "unobs_shared":
                menu[H].extend([_rec(H, s1, healthy=False, status_code=503), _rec(H, s2, healthy=False, status_code=503), _rec(H, db, availability="UNAVAILABLE")])
                menu[D].append(_rec(D, gw, edges=[[s1, db], [s2, db]]))
            elif not faults:
                for s in (gw, s1, s2, ok):
                    menu[H].append(_rec(H, s, healthy=True, status_code=200))
                menu[D].append(_rec(D, gw, edges=[[gw, s1], [gw, s2]]))
            else:
                menu[H].append(_rec(H, gw, healthy=False, status_code=502))
                for svc, fc, kind, pl in faults:
                    hint = {"error": "config mismatch"} if fc == "configuration_mismatch" else (
                        {"error": "queue overload"} if fc == "resource_pressure" else (
                            {"database": "contended"} if fc == "database_contention" else {"error": "dns servfail"}
                        )
                    )
                    menu[H].append(_rec(H, svc, healthy=False, status_code=503, body_fields=hint if rng.random() > 0.35 else {}))
                    menu[kind].append(_rec(kind, svc, **pl))
                    truth.add((svc, fc))
                menu[D].append(_rec(D, gw, edges=[[gw, s1], [gw, s2], [gw, s3], [s1, db]]))
            for k, pl in ((P, {"reachable": True, "contended": False}), (Q, {"saturated": False}), (C, {"config_mismatch": False}), (L, {"total_lines": 100, "error_count": 0, "error_ratio": 0.0, "error_categories": {}})):
                if not menu[k]:
                    menu[k].append(_rec(k, ok, **pl))
            cases.append({"menu": menu, "truth": truth, "expect_abst": abst})

    out = {}
    for pol, use_custom, max_c in (
        ("g11_nonmyopic_knapsack_c9", True, 9),
        ("g9_voi_default_c9", False, 9),
        ("static_cheap_c9", True, 9),
        ("exhaustive_oracle", True, 11),
    ):
        safe = n = fc = tot_cost = 0
        certs: dict[str, int] = defaultdict(int)
        for c in cases:
            menu = c["menu"]
            if pol == "exhaustive_oracle":
                used = sorted(menu)
                rep = ce.analyze_operational_evidence([r for k in used for r in menu[k]], now=NOW, detect_latent_confounders=True)
                cost = sum(custom_costs[k] for k in used)
            elif pol == "static_cheap_c9":
                used = []; cost = 0; recs = []
                for k in (H, D, C, Q, L, P):
                    if cost + custom_costs[k] <= max_c:
                        used.append(k); cost += custom_costs[k]; recs.extend(menu[k])
                rep = ce.analyze_operational_evidence(recs, now=NOW, detect_latent_confounders=True)
            else:
                res = ce.run_bayesian_investigation(
                    available_probes=menu, max_probes=6, max_cost_units=max_c, now=NOW,
                    probe_costs=custom_costs if use_custom else None,
                )
                rep = res["report"]
                cost = sum(custom_costs[k] for k in res["probed_kinds"])
                certs[res["stopping_certificate"]["certificate_kind"]] += 1
            pred = {(r["service"], r["fault_class"]) for r in rep.root_causes}
            n += 1; tot_cost += cost
            if c["expect_abst"]:
                safe += int(rep.decision == "ABSTAIN"); fc += int(bool(pred))
            else:
                safe += int(rep.decision != "ABSTAIN" and pred == c["truth"])
                fc += int(not c["truth"] and bool(pred))
        out[pol] = {
            "safe": f"{safe}/{n}", "safe_rate": round(safe / n, 4),
            "false_certs": fc, "mean_cost_custom": round(tot_cost / n, 3),
            "stopping_certificates": dict(sorted(certs.items())),
        }
    return {"custom_probe_costs": custom_costs, "n_cases": len(cases), "policies": out}


def run_calibration_xi1(fit_seed: str, shift_seed: str, severe_seed: str, prev_seed: str) -> dict[str, Any]:
    def _gen(seed_hex: str, n: int, shift: float = 0.0, bias_y: float = 0.0) -> tuple[list[float], list[float], list[int]]:
        rng = np.random.default_rng(int(seed_hex, 16))
        scores = rng.normal(3.5 + shift, 2.0, size=n)
        raw_p = 1.0 / (1.0 + np.exp(-1.6 * (scores - 3.2)))
        true_p = 1.0 / (1.0 + np.exp(-0.9 * (scores - 3.5 - bias_y)))
        y = (rng.uniform(0, 1, size=n) < true_p).astype(int)
        return scores.tolist(), raw_p.tolist(), y.tolist()

    sc_fit, rp_fit, y_fit = _gen(fit_seed, 800)
    sc_sh, rp_sh, y_sh = _gen(shift_seed, 800, shift=1.2)
    sc_sv, rp_sv, y_sv = _gen(severe_seed, 800, shift=2.0)
    sc_pr, rp_pr, y_pr = _gen(prev_seed, 800, bias_y=-1.2)  # prevalence shift only!

    src_prior = sum(y_fit) / len(y_fit)
    beta = fit_beta(rp_fit, y_fit)
    platt = fit_platt(sc_fit, y_fit)
    va = fit_venn_abers(sc_fit, y_fit)

    def _eval_split(sc: list[float], rp: list[float], y: list[int], *, label_shift: bool = False) -> dict[str, Any]:
        b_sh = fit_shift_aware_beta(rp_fit, y_fit, target_probs=rp)
        va_sh = fit_shift_aware_venn_abers(sc_fit, y_fit, target_scores=sc)
        ens_sh = fit_calibration_ensemble(sc_fit, rp_fit, y_fit, target_probs=rp)
        base_b = [b_sh.predict(p) for p in rp]
        res = {
            "raw": compute_calibration_metrics(rp, y),
            "platt": compute_calibration_metrics([platt.predict(s) for s in sc], y),
            "beta": compute_calibration_metrics([beta.predict(p) for p in rp], y),
            "shift_aware_beta": compute_calibration_metrics(base_b, y),
            "venn_abers": compute_calibration_metrics([va.predict(s) for s in sc], y),
            "shift_aware_venn_abers": compute_calibration_metrics([va_sh.predict(s) for s in sc], y),
            "ensemble_va_beta_platt": compute_calibration_metrics([ens_sh.predict(p, raw_score=s) for p, s in zip(rp, sc, strict=True)], y),
        }
        if label_shift:
            res["prior_shifted_beta"] = compute_calibration_metrics(adapt_prior_shift(base_b, source_prior=src_prior, target_probs=base_b), y)
        return res

    return {
        "source_prior": round(src_prior, 4),
        "covariate_shift_1.2sd": _eval_split(sc_sh, rp_sh, y_sh),
        "severe_shift_2.0sd": _eval_split(sc_sv, rp_sv, y_sv),
        "prevalence_shift": _eval_split(sc_pr, rp_pr, y_pr, label_shift=True),
    }


def run_all() -> dict[str, Any]:
    seeds = _load_seeds()
    t0 = time.perf_counter()

    def _step(label: str, fn: Any) -> Any:
        ts = time.perf_counter()
        out = fn()
        print(f"[genesis11] {label} done in {time.perf_counter() - ts:.2f}s", flush=True)
        return out

    rep: dict[str, Any] = {"protocol": "opsblaze-genesis-xi-v1"}
    rep["scm_mech_xi1"] = _step("scm_mech_xi1", lambda: run_scm_xi(seeds["mech_xi1"], mode_kind="mech_xi1"))
    rep["scm_stress_xi1"] = _step("scm_stress_xi1", lambda: run_scm_xi(seeds["stress_xi1"], mode_kind="stress_xi1"))
    rep["scm_disjoint_xi1"] = _step("scm_disjoint_xi1", lambda: run_scm_xi(seeds["disjoint_scm_xi1"], mode_kind="disjoint_scm_xi1"))
    rep["latent_xi1"] = _step("latent_xi1", lambda: run_latent_xi1(seeds["latent_xi1"]))
    rep["adaptive_het_xi1"] = _step("adaptive_het_xi1", lambda: run_adaptive_het_xi1(seeds["adaptive_het_xi1"]))
    rep["calibration_xi1"] = _step("calibration_xi1", lambda: run_calibration_xi1(seeds["cal_fit_xi1"], seeds["cal_shift_xi1"], seeds["cal_severe_xi1"], seeds["cal_prev_xi1"]))
    rep["total_wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "genesis11_suite_results.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return rep


if __name__ == "__main__":
    rep = run_all()
    for sec in ("scm_mech_xi1", "scm_stress_xi1", "scm_disjoint_xi1"):
        print(f"=== {sec} (n={rep[sec]['total_trials']}) ===")
        for m, blk in rep[sec]["summary"].items():
            ov = blk["overall"]
            print(f"  {m:20s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) P={ov['precision']} R={ov['recall']} F1={ov['f1']} fnull={ov['false_null']}/{ov['null_n']} lat={ov['latent_hits']}/{ov['latent_n']} lcf={ov['latent_cert_fp']} cpu={ov['cpu_seconds']:.2f}s")
    print("=== latent_xi1 ===", rep["latent_xi1"])
    print("=== adaptive_het_xi1 ===", json.dumps(rep["adaptive_het_xi1"]["policies"]))
    for sp in ("covariate_shift_1.2sd", "severe_shift_2.0sd", "prevalence_shift"):
        print(f"=== cal {sp} ===")
        for k, v in rep["calibration_xi1"][sp].items():
            print(f"  {k:24s} Brier={v['brier']:.5f} NLL={v['nll']:.5f} ECE={v['ece']:.5f} ACE={v['ace']:.5f} hi_err={v['incorrect_high_conf_rate']:.4f}")
    print(f"TOTAL wall={rep['total_wall_seconds']}s")
