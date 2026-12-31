"""Genesis XII frozen evaluation suite (fresh construction-disjoint xii1).

Verifies all SHA-256 seed commitments in docs/engineering/genesis_xii/design.json.
Separates calibration into 4 distinct shift regimes:
1. True label shift (P(Y) shifts, P(X|Y) fixed — identifiable from unlabeled target!)
2. Covariate shift (+1.2sd, P(Y|X) fixed — identifiable via KDE density ratio)
3. Small labeled target recalibration (n=25, 50, 100, 200)
4. Severe unidentifiable concept shift (P(Y|X) shifts, P(X) fixed — fail-closed / online recovery)
Single-agent procedural isolation disclosed: NOT equivalent to external custody.
"""

from __future__ import annotations

import hashlib
import json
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
    fit_platt,
    fit_shift_aware_venn_abers,
    fit_venn_abers,
)
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.latent_discovery import discover_latent_pag
from backend.investigator.scm_solver import fit_scm_models, localize_scm, score_scm_block
from scripts.genesis11_eval_suite import _sim_xi, _wilson_95

CACHE = Path(".venv/g12")
ROOT = Path("docs/engineering/genesis_xii")
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def run_scm_xii(seed_hex: str, *, mode_kind: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    if mode_kind == "mech_xii1":
        families = ("linear_dag", "lagged_linear", "nonlinear_tanh", "heavy_tail_ar", "latent_confounded", "dense_diamond")
        n_sys = 32
    elif mode_kind == "stress_xii1":
        families = ("extreme_10sd", "triple_root", "weight_drift", "heavy_tail_t3_ar", "contam_mixture")
        n_sys = 24
    else:
        families = ("laplace_noise", "unseen_atan_ar", "hetero_merge", "weak_dual")
        n_sys = 24

    methods = ("g10_bma_conf02", "g11_student_t_raw", "g12_ident_gated")
    stats = {
        m: {f: {"n": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0, "fnull": 0, "nn": 0, "lat": 0, "ln": 0, "lat_cert_fp": 0, "abst": 0} for f in families}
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
            elif mode_kind == "disjoint_scm_xii1":
                edges = [(0, 1), (0, 2), (1, 4), (2, 3), (3, 5)]
            else:
                edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            weights = rng.uniform(0.45, 0.90, size=(d, d)) * rng.choice([-1.0, 1.0], size=(d, d))
            base_fam = "linear_dag" if family in ("extreme_10sd", "triple_root", "weight_drift", "hetero_merge", "weak_dual") else family
            hetero = family == "hetero_merge"
            fit = _sim_xi(rng, base_fam, weights, edges, 240, (), hetero=hetero)
            cal = np.stack([_sim_xi(rng, base_fam, weights, edges, 24, (), hetero=hetero) for _ in range(39)])
            scm = fit_scm_models(fit, edges)
            c_bma = np.stack([score_scm_block(scm, cal[k], mode="bma_conformal")[0] for k in range(39)])
            c_st = np.stack([score_scm_block(scm, cal[k], mode="bma_student_t")[0] for k in range(39)])

            if mode_kind == "stress_xii1":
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
                obs = _sim_xi(rng, base_fam, weights, edges, 24, truth_nodes, latent_pair=lat_pair, mag_range=mag_r, weight_drift=w_drift, hetero=hetero)
                truth = set(truth_nodes)
                for m in methods:
                    t0 = time.process_time()
                    if m == "g10_bma_conf02":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_conformal", alpha=0.025, fitted=scm, cal_scores_cached=c_bma)
                    elif m == "g11_student_t_raw":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, fitted=scm, cal_scores_cached=c_st, suppress_confounded_roots=False)
                    else:
                        res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, fitted=scm, cal_scores_cached=c_st, suppress_confounded_roots=True)
                    cpu_s[m] += time.process_time() - t0
                    pred = set(res.selected)
                    st = stats[m][family]
                    st["n"] += 1
                    if res.identifiability_status != "IDENTIFIABLE":
                        st["abst"] += 1
                    if lat_pair is not None:
                        st["ln"] += 1
                        st["lat"] += int(res.shared_driver_possible)
                        st["lat_cert_fp"] += int(bool(pred))
                        st["exact"] += int((not pred) and res.shared_driver_possible)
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
        abst = sum(s["abst"] for s in stats[m].values())
        summary[m] = {
            "overall": {
                "n": tot_n, "exact": tot_e, "exact_rate": round(tot_e / tot_n, 4),
                "exact_ci95": _wilson_95(tot_e, tot_n),
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
                "coverage": round((tot_n - abst) / tot_n, 4),
                "false_null": fnull, "null_n": nn,
                "latent_hits": lat, "latent_n": ln, "latent_cert_fp": lcf,
                "cpu_seconds": round(cpu_s[m], 3),
            },
            "by_family": stats[m],
        }
    return {"kind": mode_kind, "total_trials": len(families) * n_sys * 6, "summary": summary}


def run_latent_xii1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_trials = 40
    syn = nonlin = delayed = double_lat = mild = nonstat = null_ok = 0
    for _ in range(n_trials):
        n = 400
        u = rng.normal(0, 1, n)
        p1 = discover_latent_pag(np.column_stack([u + rng.normal(0, 0.35, n), u + rng.normal(0, 0.35, n), rng.normal(0, 1, n)]), ["x", "y", "w"], known_residuals=np.column_stack([u + rng.normal(0, 0.25, n), u + rng.normal(0, 0.25, n), rng.normal(0, 0.5, n)]))
        syn += int(("x", "y") in p1.bidirected_latent_edges and not any("w" in e for e in p1.bidirected_latent_edges))

        u2 = rng.normal(0, 1.2, n)
        rx = np.tanh(u2) + rng.normal(0, 0.2, n); ry = np.sign(u2) * (np.abs(u2) ** 2.2) + rng.normal(0, 0.2, n); rw = rng.normal(0, 0.5, n)
        p2 = discover_latent_pag(np.column_stack([rx, ry, rw]), ["x", "y", "w"], known_residuals=np.column_stack([rx, ry, rw]))
        nonlin += int(("x", "y") in p2.bidirected_latent_edges and not any("w" in e for e in p2.bidirected_latent_edges))

        u3 = rng.normal(0, 1, n)
        dx = u3 + rng.normal(0, 0.3, n); dy = np.concatenate([[0.0], u3[:-1]]) + rng.normal(0, 0.3, n); dw = rng.normal(0, 0.5, n)
        p3 = discover_latent_pag(np.column_stack([dx, dy, dw]), ["x", "y", "w"], known_residuals=np.column_stack([dx, dy, dw]), max_lag=2)
        delayed += int(any(e[:2] == ("x", "y") and abs(e[2]) == 1 for e in p3.delayed_latent_edges))

        ua = rng.normal(0, 1, n); ub = rng.normal(0, 1, n)
        m4 = np.column_stack([ua + rng.normal(0, 0.3, n), ua + rng.normal(0, 0.3, n), ub + rng.normal(0, 0.3, n), ub + rng.normal(0, 0.3, n)])
        p4 = discover_latent_pag(m4, ["a", "b", "c", "d"], known_residuals=m4)
        double_lat += int({("a", "b"), ("c", "d")}.issubset(set(p4.bidirected_latent_edges)) and ("a", "c") not in p4.bidirected_latent_edges)

        u5 = rng.normal(0, 0.62, n)
        mx = u5 + rng.normal(0, 0.85, n); my = u5 + rng.normal(0, 0.85, n); mw = rng.normal(0, 1, n)
        p5 = discover_latent_pag(np.column_stack([mx, my, mw]), ["x", "y", "w"], known_residuals=np.column_stack([mx, my, mw]))
        mild += int(("x", "y") in p5.bidirected_latent_edges)

        # Nonstationary shared cause (bursting shared latent factor in second half only!)
        u6 = np.concatenate([rng.normal(0, 0.1, n // 2), rng.normal(0, 1.0, n // 2)])
        nx = u6 + rng.normal(0, 0.4, n); ny = u6 + rng.normal(0, 0.4, n); nw = rng.normal(0, 0.6, n)
        p6 = discover_latent_pag(np.column_stack([nx, ny, nw]), ["x", "y", "w"], known_residuals=np.column_stack([nx, ny, nw]))
        nonstat += int(("x", "y") in p6.bidirected_latent_edges and not any("w" in e for e in p6.bidirected_latent_edges))

        ni = rng.normal(0, 1, (n, 3))
        p7 = discover_latent_pag(ni, ["x", "y", "w"], known_residuals=ni)
        null_ok += int(not p7.bidirected_latent_edges and not p7.delayed_latent_edges)

    return {
        "n_per_type": n_trials,
        "sync_linear": f"{syn}/{n_trials}",
        "nonlinear_monotone": f"{nonlin}/{n_trials}",
        "time_delayed_lag1": f"{delayed}/{n_trials}",
        "double_simultaneous": f"{double_lat}/{n_trials}",
        "mild_035": f"{mild}/{n_trials}",
        "nonstationary_shared": f"{nonstat}/{n_trials}",
        "null_clean": f"{null_ok}/{n_trials}",
        "null_false_latents": n_trials - null_ok,
    }


def _rec(kind: EvidenceSourceKind, svc: str, *, age: int = 3, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, age, payload, availability], sort_keys=True, default=str)
    eid = "xii-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid, availability=availability, observed_at=NOW - timedelta(seconds=age), ingested_at=NOW, payload=payload)  # type: ignore[arg-type]


def run_adaptive_het_xii1(seed_hex: str) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    H: EvidenceSourceKind = "service_health"; D: EvidenceSourceKind = "service_dependencies"
    P: EvidenceSourceKind = "postgresql_observation"; Q: EvidenceSourceKind = "resource_queue_metrics"
    C: EvidenceSourceKind = "deployment_config_change"; L: EvidenceSourceKind = "application_logs"
    custom_costs: dict[EvidenceSourceKind, int] = {H: 1, D: 1, C: 1, Q: 2, L: 2, P: 4}
    cases = []
    for _ in range(40):
        gw, s1, s2, s3, db, ok = [f"z-{rng.randint(1000, 9999)}-{j}" for j in range(6)]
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
                    hint = {"error": "config mismatch"} if fc == "configuration_mismatch" else ({"error": "queue overload"} if fc == "resource_pressure" else ({"database": "contended"} if fc == "database_contention" else {"error": "dns servfail"}))
                    menu[H].append(_rec(H, svc, healthy=False, status_code=503, body_fields=hint if rng.random() > 0.35 else {}))
                    menu[kind].append(_rec(kind, svc, **pl))
                    truth.add((svc, fc))
                menu[D].append(_rec(D, gw, edges=[[gw, s1], [gw, s2], [gw, s3], [s1, db]]))
            for k, pl in ((P, {"reachable": True, "contended": False}), (Q, {"saturated": False}), (C, {"config_mismatch": False}), (L, {"total_lines": 100, "error_count": 0, "error_ratio": 0.0, "error_categories": {}})):
                if not menu[k]:
                    menu[k].append(_rec(k, ok, **pl))
            cases.append({"menu": menu, "truth": truth, "expect_abst": abst})

    # Verify real budget feasibility oracle (budget 9 allows {H,D,P,L}=8, {H,D,P,C}=7, {H,D,C,Q}=5).
    out = {}
    for pol, use_custom, max_c in (
        ("g12_contingent_dp_c9", True, 9),
        ("static_cheap_c9", True, 9),
        ("exhaustive_oracle_c11", True, 11),
    ):
        safe = n = fc = tot_cost = 0
        certs: dict[str, int] = defaultdict(int)
        for c in cases:
            menu = c["menu"]
            if pol == "exhaustive_oracle_c11":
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
                res = ce.run_bayesian_investigation(available_probes=menu, max_probes=6, max_cost_units=max_c, now=NOW, probe_costs=custom_costs)
                rep = res["report"]
                cost = sum(custom_costs[k] for k in res["probed_kinds"])
                assert cost <= max_c, f"budget violated: {cost} > {max_c}"
                certs[res["stopping_certificate"]["certificate_kind"]] += 1
            pred = {(r["service"], r["fault_class"]) for r in rep.root_causes}
            n += 1; tot_cost += cost
            if c["expect_abst"]:
                safe += int(rep.decision == "ABSTAIN"); fc += int(bool(pred))
            else:
                safe += int(rep.decision != "ABSTAIN" and pred == c["truth"])
                fc += int(not c["truth"] and bool(pred))
        out[pol] = {"safe": f"{safe}/{n}", "safe_rate": round(safe / n, 4), "false_certs": fc, "mean_cost_custom": round(tot_cost / n, 3), "stopping_certificates": dict(sorted(certs.items()))}
    return {"custom_probe_costs": custom_costs, "budget_cap": 9, "n_cases": len(cases), "policies": out}


def run_calibration_4regimes(fit_seed: str, label_seed: str, cov_seed: str, concept_seed: str) -> dict[str, Any]:
    # Source: P(Y=1)=0.50, X|Y=0 ~ N(2.0, 1.5), X|Y=1 ~ N(5.0, 1.5) (exact generative Bayes-optimal!)
    def _gen_label(seed_hex: str, n: int, pi1: float) -> tuple[list[float], list[float], list[int]]:
        rng = np.random.default_rng(int(seed_hex, 16))
        y = (rng.uniform(0, 1, size=n) < pi1).astype(int)
        x = np.where(y == 1, rng.normal(5.0, 1.5, size=n), rng.normal(2.0, 1.5, size=n))
        # Source Bayes-optimal p(y=1|x) under pi=0.50 (exact logit = (5-2)/1.5^2 * (x - 3.5))
        p_src = 1.0 / (1.0 + np.exp(-((3.0 / 2.25) * (x - 3.5))))
        return x.tolist(), p_src.tolist(), y.tolist()

    sc_f, rp_f, y_f = _gen_label(fit_seed, 1000, 0.50)
    b_src = fit_beta(rp_f, y_f)
    va_src = fit_venn_abers(sc_f, y_f)

    # Regime 1: TRUE Label Shift (P(Y=1): 0.50 -> 0.80, P(X|Y) STRICTLY FIXED!)
    sc_l, rp_l, y_l = _gen_label(label_seed, 1000, 0.80)
    p_base_l = [b_src.predict(p) for p in rp_l]
    p_em_l = adapt_prior_shift(p_base_l, source_prior=sum(y_f) / len(y_f), target_probs=p_base_l)

    # Regime 2: Covariate Shift (+1.2sd, P(Y|X) fixed)
    rng_c = np.random.default_rng(int(cov_seed, 16))
    sc_cf = rng_c.normal(3.5, 2.0, size=800)
    y_cf = (rng_c.uniform(0, 1, size=800) < (1.0 / (1.0 + np.exp(-0.9 * (sc_cf - 3.5))))).astype(int)
    sc_ct = rng_c.normal(4.7, 2.0, size=800)
    y_ct = (rng_c.uniform(0, 1, size=800) < (1.0 / (1.0 + np.exp(-0.9 * (sc_ct - 3.5))))).astype(int)
    va_cf = fit_venn_abers(sc_cf.tolist(), y_cf.tolist())
    va_csh = fit_shift_aware_venn_abers(sc_cf.tolist(), y_cf.tolist(), target_scores=sc_ct.tolist())

    # Regime 3 & 4: Unidentifiable Concept Shift (P(X) fixed, P(Y|X) shifts by +1.2 logit bias)
    # Show unlabeled failure vs small labeled target recalibration (n=25, 50, 100, 200)!
    rng_k = np.random.default_rng(int(concept_seed, 16))
    sc_k = rng_k.normal(3.5, 2.0, size=1000)
    y_k = (rng_k.uniform(0, 1, size=1000) < (1.0 / (1.0 + np.exp(-0.9 * (sc_k - 2.3))))).astype(int)
    rp_k = (1.0 / (1.0 + np.exp(-1.6 * (sc_k - 3.2)))).tolist()
    b_k_unlab = [b_src.predict(p) for p in rp_k]
    p_k_em = adapt_prior_shift(b_k_unlab, source_prior=0.50, target_probs=b_k_unlab)
    small_lbl: dict[str, Any] = {}
    for n_lbl in (25, 50, 100, 200):
        pl_sub = fit_platt(sc_k[:n_lbl].tolist(), y_k[:n_lbl].tolist())
        small_lbl[f"n_labels={n_lbl}"] = compute_calibration_metrics([pl_sub.predict(s) for s in sc_k[200:]], y_k[200:].tolist())

    return {
        "regime1_true_label_shift_050_to_080": {
            "unadapted_beta": compute_calibration_metrics(p_base_l, y_l),
            "unlabeled_em_prior_corrected": compute_calibration_metrics(p_em_l, y_l),
            "unadapted_venn_abers": compute_calibration_metrics([va_src.predict(s) for s in sc_l], y_l),
        },
        "regime2_covariate_shift_1.2sd": {
            "unweighted_venn_abers": compute_calibration_metrics([va_cf.predict(s) for s in sc_ct], y_ct.tolist()),
            "kde_shift_aware_venn_abers": compute_calibration_metrics([va_csh.predict(s) for s in sc_ct], y_ct.tolist()),
        },
        "regime3_4_concept_shift_unidentifiable": {
            "shift_diagnosis": "UNIDENTIFIABLE_FROM_UNLABELED_X_ALONE (P(X) invariant, P(Y|X) shifted)",
            "unadapted_beta": compute_calibration_metrics(b_k_unlab, y_k.tolist()),
            "unlabeled_em_attempt": compute_calibration_metrics(p_k_em, y_k.tolist()),
            "small_labeled_target_recalibration": small_lbl,
        },
    }


def run_all() -> dict[str, Any]:
    seeds = _load_seeds()
    t0 = time.perf_counter()

    def _step(label: str, fn: Any) -> Any:
        ts = time.perf_counter()
        out = fn()
        print(f"[genesis12] {label} done in {time.perf_counter() - ts:.2f}s", flush=True)
        return out

    rep: dict[str, Any] = {"protocol": "opsblaze-genesis-xii-v1"}
    rep["scm_mech_xii1"] = _step("scm_mech_xii1", lambda: run_scm_xii(seeds["mech_xii1"], mode_kind="mech_xii1"))
    rep["scm_stress_xii1"] = _step("scm_stress_xii1", lambda: run_scm_xii(seeds["stress_xii1"], mode_kind="stress_xii1"))
    rep["scm_disjoint_xii1"] = _step("scm_disjoint_xii1", lambda: run_scm_xii(seeds["disjoint_scm_xii1"], mode_kind="disjoint_scm_xii1"))
    rep["latent_xii1"] = _step("latent_xii1", lambda: run_latent_xii1(seeds["latent_xii1"]))
    rep["adaptive_het_xii1"] = _step("adaptive_het_xii1", lambda: run_adaptive_het_xii1(seeds["adaptive_het_xii1"]))
    rep["calibration_4regimes"] = _step("calibration_4regimes", lambda: run_calibration_4regimes(seeds["cal_fit_xii1"], seeds["cal_label_shift_xii1"], seeds["cal_cov_shift_xii1"], seeds["cal_concept_shift_xii1"]))
    rep["total_wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "genesis12_suite_results.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return rep


if __name__ == "__main__":
    rep = run_all()
    for sec in ("scm_mech_xii1", "scm_stress_xii1", "scm_disjoint_xii1"):
        print(f"=== {sec} (n={rep[sec]['total_trials']}) ===")
        for m, blk in rep[sec]["summary"].items():
            ov = blk["overall"]
            print(f"  {m:20s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) P={ov['precision']} R={ov['recall']} F1={ov['f1']} cov={ov['coverage']} fnull={ov['false_null']}/{ov['null_n']} lat={ov['latent_hits']}/{ov['latent_n']} lcf={ov['latent_cert_fp']} cpu={ov['cpu_seconds']:.2f}s")
    print("=== latent_xii1 ===", rep["latent_xii1"])
    print("=== adaptive_het_xii1 ===", json.dumps(rep["adaptive_het_xii1"]["policies"]))
    print("=== calibration_4regimes ===")
    for rname, rblk in rep["calibration_4regimes"].items():
        print(f"  [{rname}]")
        for k, v in rblk.items():
            if isinstance(v, dict) and "ece" in v:
                print(f"    {k:32s} Brier={v['brier']:.5f} NLL={v['nll']:.5f} ECE={v['ece']:.5f} ACE={v['ace']:.5f}")
            elif k == "small_labeled_target_recalibration":
                for nk, nv in v.items():
                    print(f"    {nk:32s} Brier={nv['brier']:.5f} NLL={nv['nll']:.5f} ECE={nv['ece']:.5f} ACE={nv['ace']:.5f}")
    print(f"TOTAL wall={rep['total_wall_seconds']}s")
