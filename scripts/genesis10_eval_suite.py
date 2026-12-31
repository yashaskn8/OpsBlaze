"""Genesis X frozen evaluation suite (fresh construction-disjoint x1 + real public data).

All seeds verified against docs/engineering/genesis_x/design.json SHA-256 commitments.
Single-agent procedural isolation disclosed: NOT equivalent to external custody.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
import tracemalloc
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from backend.investigator import causal_engine as ce
from backend.investigator.calibration import (
    adaptive_conformal_threshold,
    compute_calibration_metrics,
    conformal_threshold,
    fit_beta,
    fit_calibration_ensemble,
    fit_isotonic,
    fit_platt,
    fit_shift_aware_beta,
    fit_temperature,
    fit_venn_abers,
    group_conformal_thresholds,
    safe_calibrated_confidence,
)
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.latent_discovery import discover_latent_pag
from backend.investigator.predictive_engine import _evaluate_regime_stream
from backend.investigator.scm_solver import fit_scm_models, localize_scm
from scripts import genesis3_mechanism as g3
from scripts import genesis4_causal as g4
from scripts.genesis8_forecast_eval import LOSS_EVENT_THRESHOLD, WARMUP_SLOTS, _load_secondary_series, load_ripe_atlas

CACHE = Path(".venv/g10")
ROOT = Path("docs/engineering/genesis_x")
NOW = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)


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


def _sim_x(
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
    phi = 0.55 if family == "heavy_tail_ar" else 0.0
    if family == "heavy_tail_ar":
        noise = rng.standard_t(df=4.0, size=(n_rows, d)) * 0.6
    else:
        noise = rng.normal(0.0, 0.65, size=(n_rows, d))
    if phi:
        for t in range(1, n_rows):
            noise[t] += phi * noise[t - 1]
    if hetero:
        scales = 0.7 + 0.6 * np.abs(np.sin(np.linspace(0.0, 3.0, n_rows)))[:, None]
        noise *= scales
    for idx in interventions:
        noise[:, idx] += rng.uniform(*mag_range) * rng.choice([-1.0, 1.0])
    if latent_pair is not None:
        z = rng.normal(2.8, 0.8, size=n_rows)
        for idx in latent_pair:
            noise[:, idx] += z

    x = np.zeros((n_rows, d), dtype=float)
    for t in range(n_rows):
        for j in range(d):
            val = noise[t, j]
            for p in parents[j]:
                if family == "nonlinear_tanh" or (family == "mixed_linear_tanh" and (j % 2 == 1)):
                    val += w_eff[p, j] * np.tanh(x[t, p])
                elif family == "unseen_softsign":
                    val += w_eff[p, j] * (x[t, p] / (1.0 + abs(x[t, p])))
                elif family == "lagged_linear" and t > 0:
                    val += 0.6 * w_eff[p, j] * x[t, p] + 0.4 * w_eff[p, j] * x[t - 1, p]
                else:
                    val += w_eff[p, j] * x[t, p]
            x[t, j] = np.clip(val, -40.0, 40.0)
    return x


def run_scm_x(seed_hex: str, *, mode_kind: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    if mode_kind == "mech_x1":
        families = ("linear_dag", "lagged_linear", "nonlinear_tanh", "heavy_tail_ar", "latent_confounded", "dense_diamond")
        n_sys = 32
    elif mode_kind == "stress_x1":
        families = ("extreme_10sd", "triple_root", "weight_drift", "heavy_tail_ar")
        n_sys = 32
    else:  # mixed_nonlin_x1
        families = ("mixed_linear_tanh", "unseen_softsign", "heteroscedastic", "limited_history_80")
        n_sys = 24

    methods = ("g3_max", "g4_sparse", "g9_gls_hard", "g10_bma_conf05", "g10_bma_conf02", "g10_bma_pip")
    stats = {
        m: {f: {"n": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0, "fnull": 0, "nn": 0, "lat": 0, "ln": 0} for f in families}
        for m in methods
    }
    cpu_s = dict.fromkeys(methods, 0.0)
    for family in families:
        for _ in range(n_sys):
            d = 6
            edges = (
                [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (4, 5)]
                if family == "dense_diamond"
                else [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            )
            weights = rng.uniform(0.45, 0.90, size=(d, d)) * rng.choice([-1.0, 1.0], size=(d, d))
            base_fam = (
                "linear_dag" if family in ("extreme_10sd", "triple_root", "weight_drift", "heteroscedastic", "limited_history_80")
                else family
            )
            fit_n = 80 if family == "limited_history_80" else 240
            hetero = family == "heteroscedastic"
            fit = _sim_x(rng, base_fam, weights, edges, fit_n, (), hetero=hetero)
            cal = np.stack([_sim_x(rng, base_fam, weights, edges, 24, (), hetero=hetero) for _ in range(39)])
            # Fit reusable BMA SCM once per system for incremental caching verification.
            t_fit = time.process_time()
            cached_scm = fit_scm_models(fit, edges)
            fit_cost = time.process_time() - t_fit
            for bm in ("g9_gls_hard", "g10_bma_conf05", "g10_bma_conf02", "g10_bma_pip"):
                cpu_s[bm] += fit_cost

            if mode_kind == "stress_x1":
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
                mag_r = (2.6, 3.8)
                w_drift = 0.0
            for truth_nodes, lat_pair in arms:
                obs = _sim_x(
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
                        res4 = g4.localize(fit, cal, obs, (edges,))
                        pred = set(res4.selected)
                        lat_flag = bool(res4.shared_driver_possible)
                    elif m == "g9_gls_hard":
                        res = localize_scm(fit, cal, obs, edges, mode="gls_hard", alpha=0.05, fitted=cached_scm)
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    elif m == "g10_bma_conf05":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_conformal", alpha=0.05, fitted=cached_scm)
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    elif m == "g10_bma_conf02":
                        res = localize_scm(fit, cal, obs, edges, mode="bma_conformal", alpha=0.025, fitted=cached_scm)
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    else:
                        res = localize_scm(fit, cal, obs, edges, mode="bma_pip", alpha=0.05, fitted=cached_scm)
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    cpu_s[m] += time.process_time() - t0

                    st = stats[m][family]
                    st["n"] += 1
                    if lat_pair is not None:
                        st["ln"] += 1
                        st["lat"] += int(lat_flag)
                        st["exact"] += int(not pred)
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
        summary[m] = {
            "overall": {
                "n": tot_n, "exact": tot_e, "exact_rate": round(tot_e / tot_n, 4),
                "exact_ci95": _wilson_95(tot_e, tot_n),
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
                "false_null": fnull, "null_n": nn,
                "latent_hits": lat, "latent_n": ln,
                "cpu_seconds": round(cpu_s[m], 3),
            },
            "by_family": stats[m],
        }
    return {"kind": mode_kind, "total_trials": len(families) * n_sys * 6, "summary": summary}


def run_latent_x1(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_trials = 40
    syn_ok = nonlin_ok = delayed_ok = mild_ok = null_clean = 0
    for _ in range(n_trials):
        n = 400
        # 1. Synchronous linear latent confounder X <- U -> Y, W independent.
        u = rng.normal(0, 1, n)
        x = u + rng.normal(0, 0.35, n)
        y = u + rng.normal(0, 0.35, n)
        w = rng.normal(0, 1, n)
        p1 = discover_latent_pag(
            np.column_stack([x, y, w]), ["x", "y", "w"],
            known_residuals=np.column_stack([u + rng.normal(0, 0.25, n), u + rng.normal(0, 0.25, n), rng.normal(0, 0.5, n)]),
        )
        syn_ok += int(("x", "y") in p1.bidirected_latent_edges and not any("w" in e for e in p1.bidirected_latent_edges))

        # 2. Monotone nonlinear latent confounder (tanh / cubic).
        u2 = rng.normal(0, 1.2, n)
        rx = np.tanh(u2) + rng.normal(0, 0.2, n)
        ry = np.sign(u2) * (np.abs(u2) ** 2.2) + rng.normal(0, 0.2, n)
        rw = rng.normal(0, 0.5, n)
        p2 = discover_latent_pag(np.column_stack([rx, ry, rw]), ["x", "y", "w"], known_residuals=np.column_stack([rx, ry, rw]))
        nonlin_ok += int(("x", "y") in p2.bidirected_latent_edges and not any("w" in e for e in p2.bidirected_latent_edges))

        # 3. Time-delayed latent confounder U[t] -> X[t], U[t-1] -> Y[t].
        u3 = rng.normal(0, 1, n)
        dx = u3 + rng.normal(0, 0.3, n)
        dy = np.concatenate([[0.0], u3[:-1]]) + rng.normal(0, 0.3, n)
        dw = rng.normal(0, 0.5, n)
        p3 = discover_latent_pag(np.column_stack([dx, dy, dw]), ["x", "y", "w"], known_residuals=np.column_stack([dx, dy, dw]), max_lag=2)
        delayed_ok += int(any(e[:2] == ("x", "y") and abs(e[2]) == 1 for e in p3.delayed_latent_edges))

        # 4. Mild latent confounder (corr ~ 0.35 — below G9's hard 0.45!).
        u4 = rng.normal(0, 0.62, n)
        mx = u4 + rng.normal(0, 0.85, n)
        my = u4 + rng.normal(0, 0.85, n)
        mw = rng.normal(0, 1.0, n)
        p4 = discover_latent_pag(np.column_stack([mx, my, mw]), ["x", "y", "w"], known_residuals=np.column_stack([mx, my, mw]))
        mild_ok += int(("x", "y") in p4.bidirected_latent_edges)

        # 5. Null control (3 completely independent variables — must detect ZERO latent edges).
        ni = rng.normal(0, 1, (n, 3))
        p5 = discover_latent_pag(ni, ["x", "y", "w"], known_residuals=ni)
        null_clean += int(not p5.bidirected_latent_edges and not p5.delayed_latent_edges)

    return {
        "n_per_type": n_trials,
        "sync_linear_latent": f"{syn_ok}/{n_trials}",
        "nonlinear_monotone_latent": f"{nonlin_ok}/{n_trials}",
        "time_delayed_latent": f"{delayed_ok}/{n_trials}",
        "mild_035_latent": f"{mild_ok}/{n_trials}",
        "null_independent_clean": f"{null_clean}/{n_trials}",
        "total_false_latent_on_null": n_trials - null_clean,
    }


def _rec(kind: EvidenceSourceKind, svc: str, *, age: int = 3, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, age, payload, availability], sort_keys=True, default=str)
    eid = "ax-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,
        availability=availability,  # type: ignore[arg-type]
        observed_at=NOW - timedelta(seconds=age), ingested_at=NOW, payload=payload,
    )


def run_adaptive_x1(seed_hex: str) -> dict[str, Any]:
    """Unfamiliar heterogeneous probe costs, 1-3 faults, partial/delayed telemetry, stopping certs."""
    rng = random.Random(int(seed_hex, 16))
    H: EvidenceSourceKind = "service_health"
    D: EvidenceSourceKind = "service_dependencies"
    P: EvidenceSourceKind = "postgresql_observation"
    Q: EvidenceSourceKind = "resource_queue_metrics"
    C: EvidenceSourceKind = "deployment_config_change"
    L: EvidenceSourceKind = "application_logs"

    # Unfamiliar non-default cost structure (e.g., DB expensive=4, config cheap=1, logs=2, queue=2).
    custom_costs: dict[EvidenceSourceKind, int] = {H: 1, D: 1, C: 1, Q: 2, L: 2, P: 4}
    cases = []
    for i in range(40):
        svcs = [f"u-{rng.randint(1000, 9999)}-{j}" for j in range(6)]
        gw, s1, s2, s3, db, ok = svcs
        for label, faults, abst in (
            ("dual_cfg_queue", [(s1, "configuration_mismatch", C, {"config_mismatch": True}), (s2, "resource_pressure", Q, {"saturated": True})], False),
            ("dual_db_dns", [(db, "database_contention", P, {"reachable": True, "ungranted_locks": 7}), (s3, "dns_failure", L, {"total_lines": 100, "error_count": 20, "error_ratio": 0.2, "error_categories": {"dns_servfail": 20}})], False),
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
    for pol, use_custom, max_p, max_c in (
        ("g10_voi_per_cost_c9", True, 6, 9),
        ("g9_voi_default_c9", False, 6, 9),
        ("static_cheap_c9", True, 6, 9),
        ("exhaustive_oracle", True, 6, 11),
    ):
        safe = n = fc = 0
        tot_cost = 0
        cert_counts: dict[str, int] = defaultdict(int)
        for c in cases:
            menu = c["menu"]
            if pol == "exhaustive_oracle":
                used = sorted(menu)
                rep = ce.analyze_operational_evidence([r for k in used for r in menu[k]], now=NOW, detect_latent_confounders=True)
                cost = sum(custom_costs[k] for k in used)
            elif pol == "static_cheap_c9":
                used = []
                cost = 0
                recs = []
                for k in (H, D, C, Q, L, P):
                    if len(used) < max_p and cost + custom_costs[k] <= max_c:
                        used.append(k)
                        cost += custom_costs[k]
                        recs.extend(menu[k])
                rep = ce.analyze_operational_evidence(recs, now=NOW, detect_latent_confounders=True)
            else:
                res = ce.run_bayesian_investigation(
                    available_probes=menu, max_probes=max_p, max_cost_units=max_c, now=NOW,
                    probe_costs=custom_costs if use_custom else None,
                )
                rep = res["report"]
                cost = sum(custom_costs[k] for k in res["probed_kinds"])
                cert_counts[res["stopping_certificate"]["certificate_kind"]] += 1
            pred = {(r["service"], r["fault_class"]) for r in rep.root_causes}
            n += 1
            tot_cost += cost
            if c["expect_abst"]:
                safe += int(rep.decision == "ABSTAIN")
                fc += int(bool(pred))
            else:
                safe += int(rep.decision != "ABSTAIN" and pred == c["truth"])
                fc += int(not c["truth"] and bool(pred))
        out[pol] = {
            "safe": f"{safe}/{n}", "safe_rate": round(safe / n, 4),
            "false_certs": fc, "mean_cost_custom": round(tot_cost / n, 3),
            "stopping_certificates": dict(sorted(cert_counts.items())),
        }
    return {"custom_probe_costs": custom_costs, "n_cases": len(cases), "policies": out}


def run_onset_forecast_x() -> dict[str, Any]:
    data, meta = load_ripe_atlas()
    test_idx = list(range(8, 32))
    atlas = {}
    for h in (1, 3, 6, 12):
        atlas[f"{h * 5}m"] = _evaluate_regime_stream(
            data, test_idx, h, event_threshold=LOSS_EVENT_THRESHOLD,
            eval_start=WARMUP_SLOTS, period_slots=288, step_minutes=5, fixed_threshold=0.10,
        )
    secondary = {}
    for name, arr, thr, period, step_m, _upper in _load_secondary_series():
        secondary[name] = {
            f"{h * step_m}m": _evaluate_regime_stream(
                arr, [0], h, event_threshold=thr, eval_start=1000,
                period_slots=period, step_minutes=step_m, fixed_threshold=0.10,
            )
            for h in (1, 3, 6)
        }
    return {
        "dataset_meta": meta,
        "lead_time_audit": "STRICT_IN_HORIZON_1_TO_H_ONLY",
        "ripe_atlas_regime_test": atlas,
        "secondary_regime_test": secondary,
    }


def run_calibration_x(fit_seed: str, eval_seed: str, shift_seed: str, large_seed: str) -> dict[str, Any]:
    def _gen(seed_hex: str, n: int, shift: float = 0.0) -> tuple[list[float], list[float], list[int]]:
        rng = np.random.default_rng(int(seed_hex, 16))
        scores = rng.normal(3.5 + shift, 2.0, size=n)
        raw_p = 1.0 / (1.0 + np.exp(-1.6 * (scores - 3.2)))
        true_p = 1.0 / (1.0 + np.exp(-0.9 * (scores - 3.5)))
        y = (rng.uniform(0, 1, size=n) < true_p).astype(int)
        return scores.tolist(), raw_p.tolist(), y.tolist()

    sc_fit, rp_fit, y_fit = _gen(fit_seed, 600)
    sc_ev, rp_ev, y_ev = _gen(eval_seed, 600)
    sc_sh, rp_sh, y_sh = _gen(shift_seed, 600, shift=1.2)
    sc_lg, rp_lg, y_lg = _gen(large_seed, 2000)

    platt = fit_platt(sc_fit, y_fit)
    temp = fit_temperature(rp_fit, y_fit)
    beta = fit_beta(rp_fit, y_fit)
    iso = fit_isotonic(sc_fit, y_fit)
    va = fit_venn_abers(sc_fit, y_fit)
    beta_sh = fit_shift_aware_beta(rp_fit, y_fit, target_probs=rp_sh)
    ens = fit_calibration_ensemble(sc_fit, rp_fit, y_fit)
    ens_sh = fit_calibration_ensemble(sc_fit, rp_fit, y_fit, target_probs=rp_sh)

    conf_q = conformal_threshold([abs(y - p) for p, y in zip(rp_fit, y_fit, strict=True)], alpha=0.10)
    aci_q, aci_cov = adaptive_conformal_threshold([beta_sh.predict(p) for p in rp_sh], y_sh, alpha=0.10)
    grp_q = group_conformal_thresholds({
        "in_dist": [abs(y - beta.predict(p)) for p, y in zip(rp_fit, y_fit, strict=True)],
        "shifted": [abs(y - beta_sh.predict(p)) for p, y in zip(rp_sh[:200], y_sh[:200], strict=True)],
    }, alpha=0.10)

    def _eval_set(scores: list[float], raw_p: list[float], y: list[int], *, shifted: bool = False) -> dict[str, Any]:
        return {
            "raw_heuristic": compute_calibration_metrics(raw_p, y),
            "platt": compute_calibration_metrics([platt.predict(s) for s in scores], y),
            "temperature": compute_calibration_metrics([temp.predict(p) for p in raw_p], y),
            "beta": compute_calibration_metrics([beta.predict(p) for p in raw_p], y),
            "shift_aware_beta": compute_calibration_metrics([beta_sh.predict(p) for p in raw_p], y),
            "isotonic": compute_calibration_metrics([iso.predict(s) for s in scores], y),
            "venn_abers": compute_calibration_metrics([va.predict(s) for s in scores], y),
            "ensemble_va_beta_platt": compute_calibration_metrics(
                [(ens_sh if shifted else ens).predict(p, raw_score=s) for p, s in zip(raw_p, scores, strict=True)], y,
            ),
            "conformal_90_coverage": round(sum(abs(yi - pi) <= conf_q for pi, yi in zip(raw_p, y, strict=True)) / len(y), 4),
        }

    # Verify epistemic/aleatoric decomposition & fail-closed degradation.
    va_sample = safe_calibrated_confidence(3.5, va)
    return {
        "in_distribution_n600": _eval_set(sc_ev, rp_ev, y_ev),
        "shifted_n600": _eval_set(sc_sh, rp_sh, y_sh, shifted=True),
        "in_distribution_n2000": _eval_set(sc_lg, rp_lg, y_lg),
        "aci_shifted_90": {"final_q": aci_q, "empirical_coverage": aci_cov},
        "group_conformal_90": grp_q,
        "venn_abers_sample_output": va_sample,
        "ensemble_weights_id": list(ens.weights),
    }


def run_perf_scaling() -> dict[str, Any]:
    rng = np.random.default_rng(202610)
    out = {}
    for d in (6, 12, 20):
        edges = [(i, i + 1) for i in range(d - 1)]
        fit = rng.normal(0, 1, size=(240, d))
        cal = rng.normal(0, 1, size=(39, 24, d))
        obs = rng.normal(0, 1, size=(24, d))
        tracemalloc.start()
        t_fit0 = time.perf_counter()
        fitted = fit_scm_models(fit, edges)
        fit_ms = (time.perf_counter() - t_fit0) * 1000.0
        lats = []
        for _ in range(10):
            ts = time.perf_counter()
            localize_scm(fit, cal, obs, edges, mode="bma_conformal", fitted=fitted)
            lats.append((time.perf_counter() - ts) * 1000.0)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        lats.sort()
        out[f"d={d}"] = {
            "fit_ms": round(fit_ms, 2),
            "score_p50_ms": round(lats[len(lats) // 2], 2),
            "score_p95_ms": round(lats[min(len(lats) - 1, int(0.95 * len(lats)))], 2),
            "peak_traced_bytes": peak,
        }
    return out


def audit_archived_real_rca() -> dict[str, Any]:
    """Read-only summary of authentic archived OpenRCA & RCAEval scores (NO fake reruns!)."""
    out: dict[str, Any] = {
        "local_raw_openrca_archives": False,
        "local_raw_rcaeval_archives": False,
        "access_limitation": (
            "Raw multi-GB OpenRCA banking/telecom traces and RCAEval raw zips are executed in "
            "GitHub Actions CI (see docs/engineering/TITAN_OMEGA_XII_FINAL_REPORT.md run 51957766248 "
            "and RCA_BENCHMARK_REPORT.md runs 50312533022/50314588246); only pre-scored result JSONs "
            "exist in local .venv/xvii/."
        ),
    }
    ap = Path(".venv/xvii/replay/archived-rca.json")
    if ap.exists():
        d = json.loads(ap.read_text(encoding="utf-8"))
        out["openrca_archived_summary"] = {
            "case_count": len(d.get("cases", [])),
            "input_sha256": d.get("input_sha256"),
            "metrics": d.get("metrics"),
            "scope": d.get("scope"),
            "promotion_eligible": d.get("promotion_eligible"),
        }
    rp = Path(".venv/xvii/rca-results.json")
    if rp.exists():
        rows = json.loads(rp.read_text(encoding="utf-8"))
        by_ds_arm: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "top1": 0, "top3": 0})
        for r in rows:
            k = f"{r['dataset']}/{r['arm']}"
            by_ds_arm[k]["n"] += 1
            by_ds_arm[k]["top1"] += int(r["rank"] == 1)
            by_ds_arm[k]["top3"] += int(r["rank"] <= 3)
        out["rcaeval_archived_summary"] = dict(sorted(by_ds_arm.items()))
    return out


def run_all() -> dict[str, Any]:
    seeds = _load_seeds()
    t_start = time.perf_counter()

    def _step(label: str, fn: Any) -> Any:
        ts = time.perf_counter()
        res = fn()
        print(f"[genesis10] {label} done in {time.perf_counter() - ts:.2f}s", flush=True)
        return res

    report: dict[str, Any] = {"protocol": "opsblaze-genesis-x-v1"}
    report["scm_mech_x1"] = _step("scm_mech_x1", lambda: run_scm_x(seeds["mech_x1"], mode_kind="mech_x1"))
    report["scm_stress_x1"] = _step("scm_stress_x1", lambda: run_scm_x(seeds["stress_x1"], mode_kind="stress_x1"))
    report["scm_mixed_nonlin_x1"] = _step("scm_mixed_nonlin_x1", lambda: run_scm_x(seeds["mixed_nonlin_x1"], mode_kind="mixed_nonlin_x1"))
    report["latent_x1"] = _step("latent_x1", lambda: run_latent_x1(seeds["latent_x1"]))
    report["adaptive_x1"] = _step("adaptive_x1", lambda: run_adaptive_x1(seeds["adaptive_x1"]))
    report["onset_forecast_x"] = _step("onset_forecast_x", run_onset_forecast_x)
    report["calibration_x"] = _step("calibration_x", lambda: run_calibration_x(
        seeds["cal_fit_x1"], seeds["cal_eval_x1"], seeds["cal_shift_x1"], seeds["cal_large_x1"],
    ))
    report["perf_scaling"] = _step("perf_scaling", run_perf_scaling)
    report["archived_real_rca_audit"] = _step("archived_real_rca_audit", audit_archived_real_rca)
    report["total_wall_seconds"] = round(time.perf_counter() - t_start, 2)
    (CACHE / "genesis10_suite_results.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_all()
    for sec in ("scm_mech_x1", "scm_stress_x1", "scm_mixed_nonlin_x1"):
        print(f"=== {sec} (n={rep[sec]['total_trials']}) ===")
        for m, blk in rep[sec]["summary"].items():
            ov = blk["overall"]
            print(f"  {m:16s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) P={ov['precision']} R={ov['recall']} F1={ov['f1']} fnull={ov['false_null']}/{ov['null_n']} lat={ov['latent_hits']}/{ov['latent_n']} cpu={ov['cpu_seconds']:.2f}s")
    print("=== latent_x1 ===", rep["latent_x1"])
    print("=== adaptive_x1 ===", json.dumps(rep["adaptive_x1"]["policies"]))
    print("=== RIPE Atlas 5m onset (STRICT in-horizon lead 1..1 slot ONLY!) ===")
    blk5 = rep["onset_forecast_x"]["ripe_atlas_regime_test"]["5m"]["onset"]
    for m in ("trailing_prevalence", "sticky_hmm", "survival_hazard", "onset_logistic", "evt_tail_risk", "hawkes_process", "bocpd", "hsmm_hazard", "cusum_glr", "cross_probe_precursor", "regime_ensemble", "regime_ensemble_x"):
        r = blk5[m]
        print(f"  {m:22s} Brier={r['brier']:.5f} PR={r['pr_auc']} ECE={r['ece_10bin']:.5f} det={r['detected_in_horizon']}/{r['total_onsets']}(thr={r['threshold']}) det@0.10={r['at_fixed_thr_010']['detected_in_horizon']}/{r['total_onsets']} fa/d={r['false_alerts_per_unit_day']} lead={r['mean_in_horizon_lead_min']}m prec_sub={r.get('precursor_subset_pr_auc')}")
    print("=== Calibration in_dist_n2000 / shifted_n600 ===")
    for sp in ("in_distribution_n600", "shifted_n600", "in_distribution_n2000"):
        print(f"  [{sp}]")
        for m in ("raw_heuristic", "platt", "beta", "shift_aware_beta", "venn_abers", "ensemble_va_beta_platt"):
            r = rep["calibration_x"][sp][m]
            print(f"    {m:24s} Brier={r['brier']:.5f} NLL={r['nll']:.5f} ECE={r['ece']:.5f} ACE={r['ace']:.5f} hi_err={r['incorrect_high_conf_rate']:.4f}")
    print("  ACI shifted:", rep["calibration_x"]["aci_shifted_90"], "group:", rep["calibration_x"]["group_conformal_90"])
    print("=== Perf Scaling ===", rep["perf_scaling"])
    print(f"TOTAL wall={rep['total_wall_seconds']}s")
