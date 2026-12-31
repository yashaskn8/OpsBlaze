"""Genesis IX frozen evaluation suite (fresh disjoint synthetic + real public datasets).

All seeds verified against docs/engineering/genesis_ix/design.json SHA-256 commitments.
Single-agent procedural isolation disclosed: NOT equivalent to external custody.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from backend.investigator import causal_engine as ce
from backend.investigator.calibration import (
    compute_calibration_metrics,
    conformal_threshold,
    fit_beta,
    fit_isotonic,
    fit_platt,
    fit_temperature,
    safe_calibrated_confidence,
)
from backend.investigator.domain_models import evaluate_banking_domain, evaluate_telecom_domain
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.latent_discovery import classify_common_cause_structure, discover_latent_pag
from backend.investigator.predictive_engine import _evaluate_regime_stream
from backend.investigator.scm_solver import localize_scm
from scripts import genesis3_mechanism as g3
from scripts import genesis4_causal as g4
from scripts import genesis5_causal as g5
from scripts.genesis8_forecast_eval import LOSS_EVENT_THRESHOLD, WARMUP_SLOTS, _load_secondary_series, load_ripe_atlas

CACHE = Path(".venv/g9")
ROOT = Path("docs/engineering/genesis_ix")
NOW = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)


def _load_seeds() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"seed commitment mismatch: {k}")
    return seeds


def _rec(kind: EvidenceSourceKind, svc: str, *, age: int = 3, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    raw = json.dumps([kind, svc, age, payload, availability], sort_keys=True, default=str)
    eid = "ev-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return build_evidence_record(
        source_kind=kind,
        source_id=kind,
        target_service=svc,
        evidence_id=eid,
        availability=availability,  # type: ignore[arg-type]
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW,
        payload=payload,
    )


def _wilson_95(k: int, n: int) -> list[float | None]:
    if n <= 0:
        return [None, None]
    z = 1.959963984540054
    p = k / n
    den = 1.0 + z * z / n
    ctr = (p + z * z / (2.0 * n)) / den
    half = z * float(np.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / den
    return [round(max(0.0, ctr - half), 4), round(min(1.0, ctr + half), 4)]


# ---------------------------------------------------------------------------
# 1. Fixed-physics continuous SCM benchmarks: mech_v2 & mech_stress_v2
#    (Each system keeps its OWN physical weights across fit, cal, and obs!)
# ---------------------------------------------------------------------------
def _sim_with_weights(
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
                if family == "nonlinear_tanh":
                    val += w_eff[p, j] * np.tanh(x[t, p])
                elif family == "lagged_linear" and t > 0:
                    val += 0.6 * w_eff[p, j] * x[t, p] + 0.4 * w_eff[p, j] * x[t - 1, p]
                else:
                    val += w_eff[p, j] * x[t, p]
            x[t, j] = np.clip(val, -40.0, 40.0)
    return x


def run_scm_benchmark(seed_hex: str, *, stress: bool = False) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    families = (
        ("extreme_10sd", "triple_root", "weight_drift", "heavy_tail_ar")
        if stress
        else ("linear_dag", "lagged_linear", "nonlinear_tanh", "heavy_tail_ar", "latent_confounded", "dense_diamond")
    )
    methods = ("g3_max", "g4_sparse", "g5_sparse", "g9_woodbury_gls")
    stats: dict[str, dict[str, dict[str, int]]] = {
        m: {f: {"n": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0, "fnull": 0, "nn": 0, "lat": 0, "ln": 0} for f in families}
        for m in methods
    }
    cpu_s = dict.fromkeys(methods, 0.0)
    n_sys = 32
    for family in families:
        for _ in range(n_sys):
            d = 6
            edges = (
                [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (4, 5)]
                if family == "dense_diamond"
                else [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
            )
            weights = rng.uniform(0.45, 0.90, size=(d, d)) * rng.choice([-1.0, 1.0], size=(d, d))
            base_fam = "linear_dag" if family in ("extreme_10sd", "triple_root", "weight_drift") else family
            fit = _sim_with_weights(rng, base_fam, weights, edges, 240, ())
            cal = np.stack([_sim_with_weights(rng, base_fam, weights, edges, 24, ()) for _ in range(39)])
            if stress:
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
                obs = _sim_with_weights(
                    rng, base_fam, weights, edges, 24, truth_nodes,
                    latent_pair=lat_pair, mag_range=mag_r, weight_drift=w_drift,
                )
                truth = set(truth_nodes)
                for m in methods:
                    t0 = time.process_time()
                    lat_flag = False
                    if m == "g3_max":
                        pred = set(g3.localize(fit, cal, obs, (edges,)).selected)
                    elif m == "g4_sparse":
                        res = g4.localize(fit, cal, obs, (edges,))
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    elif m == "g5_sparse":
                        res = g5.localize(fit, cal, obs, (edges,))
                        pred = set(res.selected)
                        lat_flag = bool(res.shared_driver_possible)
                    else:
                        res = localize_scm(fit, cal, obs, edges)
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
    return {"stress": stress, "total_trials": len(families) * n_sys * 6, "summary": summary}


# ---------------------------------------------------------------------------
# 2. Latent common-cause discovery benchmark (continuous PAG + discrete)
# ---------------------------------------------------------------------------
def run_latent_benchmark(seed_hex: str) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed_hex, 16))
    n_trials = 32
    cont_hits = cont_total = 0
    # Continuous PAG: X <- U -> Y (latent confounder U) vs X -> Z <- Y (collider) with residuals.
    for _ in range(n_trials):
        n = 400
        u = rng.normal(0, 1, n)
        x = u + rng.normal(0, 0.35, n)
        y = u + rng.normal(0, 0.35, n)
        z = 0.8 * x + 0.8 * y + rng.normal(0, 0.3, n)
        w = rng.normal(0, 1, n)
        mat = np.column_stack([x, y, z, w])
        res_xy = np.column_stack([u + rng.normal(0, 0.2, n), u + rng.normal(0, 0.2, n), rng.normal(0, 0.3, n), rng.normal(0, 0.3, n)])
        pag = discover_latent_pag(mat, ["x", "y", "z", "w"], known_residuals=res_xy)
        cont_total += 1
        if ("x", "y") in pag.bidirected_latent_edges and not any("w" in e for e in pag.bidirected_latent_edges):
            cont_hits += 1

    # Discrete 6-class structural distinction
    classes = (
        "INDEPENDENT_SIMULTANEOUS_FAULTS",
        "COMMON_DOWNSTREAM_ROOT",
        "UNOBSERVED_SHARED_DEPENDENCY",
        "LATENT_COMMON_CAUSE_UNDECLARED",
        "FEEDBACK_LOOP_UNRESOLVED",
        "INCIDENTAL_OR_INSUFFICIENT",
    )
    disc_stats = {c: {"correct": 0, "n": 0} for c in classes}
    for _ in range(n_trials):
        svcs = [f"s{x}" for x in rng.choice(900_000, size=5, replace=False)]
        a, b, c_node, d_node, spare = svcs
        cases = [
            ("INDEPENDENT_SIMULTANEOUS_FAULTS",
             dict(degraded_services=[a, b], typed_local_faults={a: "database_contention", b: "resource_pressure"},
                  healthy_services={spare}, dependency_edges=[(a, c_node), (b, c_node)])),
            ("COMMON_DOWNSTREAM_ROOT",
             dict(degraded_services=[a, b, c_node], typed_local_faults={c_node: "dependency_unavailable"},
                  healthy_services={spare}, dependency_edges=[(a, c_node), (b, c_node)])),
            ("UNOBSERVED_SHARED_DEPENDENCY",
             dict(degraded_services=[a, b], typed_local_faults={},
                  healthy_services={spare}, dependency_edges=[(a, d_node), (d_node, c_node), (b, c_node)],
                  unavailable_services={c_node})),
            ("LATENT_COMMON_CAUSE_UNDECLARED",
             dict(degraded_services=[a, b], typed_local_faults={},
                  healthy_services={spare}, dependency_edges=[(d_node, a), (d_node, b)])),
            ("FEEDBACK_LOOP_UNRESOLVED",
             dict(degraded_services=[a, b], typed_local_faults={},
                  healthy_services={spare}, dependency_edges=[(a, b), (b, a)])),
            ("INCIDENTAL_OR_INSUFFICIENT",
             dict(degraded_services=[a], typed_local_faults={},
                  healthy_services={spare}, dependency_edges=[(d_node, a)])),
        ]
        for expected, kwargs in cases:
            out = classify_common_cause_structure(**kwargs)
            disc_stats[expected]["n"] += 1
            if out["classification"] == expected:
                disc_stats[expected]["correct"] += 1

    dt = sum(v["correct"] for v in disc_stats.values())
    dn = sum(v["n"] for v in disc_stats.values())
    return {
        "continuous_pag_latent_recovery": {"hits": cont_hits, "n": cont_total, "rate": round(cont_hits / cont_total, 4)},
        "discrete_6class": {"correct": dt, "n": dn, "rate": round(dt / dn, 4), "ci95": _wilson_95(dt, dn), "by_class": disc_stats},
    }


# ---------------------------------------------------------------------------
# 3. Fresh Banking & Telecom Generalization (topology-valid, independent gens!)
# ---------------------------------------------------------------------------
def run_domain_benchmark(seed_hex: str, domain: str, n_blocks: int = 40) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    stats = {"domain_model": {"exact": 0, "n": 0, "tp": 0, "fp": 0, "fn": 0, "fc": 0},
             "causal_engine_g9": {"exact": 0, "n": 0, "tp": 0, "fp": 0, "fn": 0, "fc": 0}}
    by_fam: dict[str, dict[str, int]] = {}
    for _ in range(n_blocks):
        if domain == "banking":
            gw, auth, settle, repl, ledger, tx, spare = [f"{p}-{rng.randint(100,999)}" for p in ("gw", "auth", "stl", "rpl", "ldg", "tx", "ok")]
            edges = [[gw, auth], [gw, settle], [gw, repl], [gw, tx], [auth, ledger], [settle, ledger], [repl, ledger], [tx, ledger]]
            scenarios = [
                ("bank_payment_auth", [(auth, "payment_authorization_failure", "application_logs", {"total_lines": 200, "error_count": 30, "error_ratio": 0.15, "error_categories": {"payment_auth_decline": 30}})], False),
                ("bank_replication", [(repl, "replication_failure", "application_logs", {"total_lines": 200, "error_count": 28, "error_ratio": 0.14, "error_categories": {"wal_lag_replication": 28}})], False),
                ("bank_ledger_incons", [(ledger, "ledger_inconsistency", "application_logs", {"total_lines": 200, "error_count": 22, "error_ratio": 0.11, "error_categories": {"ledger_mismatch": 22}})], False),
                ("bank_dup_proc", [(tx, "duplicate_processing", "application_logs", {"total_lines": 200, "error_count": 24, "error_ratio": 0.12, "error_categories": {"duplicate_txn": 24}})], False),
                ("bank_reconcil", [(settle, "reconciliation_mismatch", "application_logs", {"total_lines": 200, "error_count": 20, "error_ratio": 0.10, "error_categories": {"reconciliation_break": 20}})], False),
                ("bank_dual_db_stl", [
                    (ledger, "database_contention", "postgresql_observation", {"reachable": True, "ungranted_locks": 8}),
                    (settle, "settlement_delay", "application_logs", {"total_lines": 200, "error_count": 26, "error_ratio": 0.13, "error_categories": {"settlement_batch_delay": 26}}),
                ], True),
                ("bank_dual_repl_cfg", [
                    (repl, "replication_failure", "application_logs", {"total_lines": 200, "error_count": 30, "error_ratio": 0.15, "error_categories": {"replica_lag_error": 30}}),
                    (auth, "configuration_mismatch", "deployment_config_change", {"config_mismatch": True}),
                ], False),
                ("bank_healthy_ctrl", [], False),
            ]
        else:
            gw, dns, bgp, link, edge_r, core, spare = [f"{p}-{rng.randint(100,999)}" for p in ("pop", "dns", "bgp", "lnk", "edg", "cor", "ok")]
            edges = [[gw, dns], [gw, bgp], [gw, link], [gw, edge_r], [dns, core], [bgp, core], [link, core], [edge_r, core]]
            scenarios = [
                ("tel_dns", [(dns, "dns_failure", "application_logs", {"total_lines": 200, "error_count": 30, "error_ratio": 0.15, "error_categories": {"dns_servfail": 30}})], False),
                ("tel_bgp", [(bgp, "routing_instability", "application_logs", {"total_lines": 200, "error_count": 28, "error_ratio": 0.14, "error_categories": {"bgp_route_flap": 28}})], False),
                ("tel_fib_rib", [(edge_r, "control_data_plane_inconsistency", "application_logs", {"total_lines": 200, "error_count": 24, "error_ratio": 0.12, "error_categories": {"rib_fib_mismatch": 24}})], False),
                ("tel_pkt_loss", [(link, "packet_loss", "timeseries_metrics", {"anomalous": True, "max_shift_score": 7.0, "earliest_onset_offset": 10, "indicator_scores": {"packet_loss_ratio": {"score": 7.0, "onset_offset_steps": 10}}})], False),
                ("tel_congestion", [(link, "network_congestion", "timeseries_metrics", {"anomalous": True, "max_shift_score": 6.5, "earliest_onset_offset": 8, "indicator_scores": {"ecn_mark_congestion": {"score": 6.5, "onset_offset_steps": 8}}})], False),
                ("tel_link_deg", [(link, "link_degradation", "timeseries_metrics", {"anomalous": True, "max_shift_score": 6.2, "earliest_onset_offset": 9, "indicator_scores": {"jitter_rtt_spike": {"score": 6.2, "onset_offset_steps": 9}}})], False),
                ("tel_dual_dns_loss", [
                    (dns, "dns_failure", "application_logs", {"total_lines": 200, "error_count": 26, "error_ratio": 0.13, "error_categories": {"dns_lookup_failure": 26}}),
                    (link, "packet_loss", "timeseries_metrics", {"anomalous": True, "max_shift_score": 7.5, "earliest_onset_offset": 10, "indicator_scores": {"packet_loss_ratio": {"score": 7.5, "onset_offset_steps": 10}}}),
                ], False),
                ("tel_healthy_ctrl", [], False),
            ]

        for fam, faults, is_suppressed_symptom in scenarios:
            recs = [_rec("service_dependencies", gw, edges=edges), _rec("service_health", spare, healthy=True, status_code=200)]
            if faults:
                recs.append(_rec("service_health", gw, healthy=False, status_code=502))
            else:
                recs.append(_rec("service_health", gw, healthy=True, status_code=200))
            expected_ce = set()
            expected_dm = set()
            for svc, fclass, kind, payload in faults:
                recs.append(_rec("service_health", svc, healthy=False, status_code=503))
                recs.append(_rec(kind, svc, **payload))  # type: ignore[arg-type]
                expected_ce.add((svc, fclass))
                if not (is_suppressed_symptom and fclass == "settlement_delay"):
                    expected_dm.add((svc, fclass))
            rng.shuffle(recs)

            dm = evaluate_banking_domain(recs, now=NOW) if domain == "banking" else evaluate_telecom_domain(recs, now=NOW)
            dm_pred = set(map(tuple, dm["roots"]))
            rep = ce.analyze_operational_evidence(recs, now=NOW, detect_latent_confounders=True)
            ce_pred = {(r["service"], r["fault_class"]) for r in rep.root_causes}

            for key, pred, truth in (("domain_model", dm_pred, expected_dm), ("causal_engine_g9", ce_pred, expected_ce)):
                st = stats[key]
                st["n"] += 1
                st["exact"] += int(pred == truth)
                st["tp"] += len(pred & truth)
                st["fp"] += len(pred - truth)
                st["fn"] += len(truth - pred)
                if not truth and pred:
                    st["fc"] += 1
            bf = by_fam.setdefault(fam, {"n": 0, "dm_exact": 0, "ce_exact": 0})
            bf["n"] += 1
            bf["dm_exact"] += int(dm_pred == expected_dm)
            bf["ce_exact"] += int(ce_pred == expected_ce)

    out = {"domain": domain, "by_family": by_fam}
    for k, st in stats.items():
        tp, fp, fn = st["tp"], st["fp"], st["fn"]
        out[k] = {
            **st,
            "exact_rate": round(st["exact"] / st["n"], 4),
            "ci95": _wilson_95(st["exact"], st["n"]),
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
        }
    return out


# ---------------------------------------------------------------------------
# 4. Pre-incident onset vs continuation forecasting (real public datasets!)
# ---------------------------------------------------------------------------
def run_onset_forecast_benchmark() -> dict[str, Any]:
    data, meta = load_ripe_atlas()
    test_idx = list(range(8, 32))
    atlas = {}
    for h in (1, 3, 6, 12):
        res = _evaluate_regime_stream(
            data, test_idx, h, event_threshold=LOSS_EVENT_THRESHOLD,
            eval_start=WARMUP_SLOTS, period_slots=288, step_minutes=5,
        )
        atlas[f"{h * 5}m"] = res
    secondary = {}
    for name, arr, thr, period, step_m, _upper in _load_secondary_series():
        secondary[name] = {
            f"{h * step_m}m": _evaluate_regime_stream(
                arr, [0], h, event_threshold=thr, eval_start=1000,
                period_slots=period, step_minutes=step_m,
            )
            for h in (1, 3, 6)
        }
    return {
        "dataset_meta": meta,
        "ripe_atlas_regime_test": atlas,
        "secondary_regime_test": secondary,
        "data_provenance": "Real public historical archives ONLY (zero synthetic data, zero NaN zero-fill).",
    }


# ---------------------------------------------------------------------------
# 5. Separate calibration fit -> untouched calibration eval (incl. OOD/shift)
# ---------------------------------------------------------------------------
def run_calibration_benchmark(fit_seed: str, eval_seed: str) -> dict[str, Any]:
    def _gen(seed_hex: str, n: int, shift: float = 0.0) -> tuple[list[float], list[float], list[int]]:
        rng = np.random.default_rng(int(seed_hex, 16))
        scores = rng.normal(3.5 + shift, 2.0, size=n)
        # Slightly overconfident heuristic score-to-prob mapping
        raw_p = 1.0 / (1.0 + np.exp(-1.6 * (scores - 3.2)))
        true_p = 1.0 / (1.0 + np.exp(-0.9 * (scores - 3.5)))
        y = (rng.uniform(0, 1, size=n) < true_p).astype(int)
        return scores.tolist(), raw_p.tolist(), y.tolist()

    sc_fit, rp_fit, y_fit = _gen(fit_seed, 400)
    sc_ev, rp_ev, y_ev = _gen(eval_seed, 600)
    sc_sh, rp_sh, y_sh = _gen(eval_seed, 600, shift=1.2)

    platt = fit_platt(sc_fit, y_fit)
    temp = fit_temperature(rp_fit, y_fit)
    beta = fit_beta(rp_fit, y_fit)
    iso = fit_isotonic(sc_fit, y_fit)
    conf_q = conformal_threshold([abs(y - p) for p, y in zip(rp_fit, y_fit, strict=True)], alpha=0.10)

    def _eval_all(scores: list[float], raw_p: list[float], y: list[int]) -> dict[str, Any]:
        return {
            "raw_heuristic": compute_calibration_metrics(raw_p, y),
            "platt": compute_calibration_metrics([platt.predict(s) for s in scores], y),
            "temperature": compute_calibration_metrics([temp.predict(p) for p in raw_p], y),
            "beta": compute_calibration_metrics([beta.predict(p) for p in raw_p], y),
            "isotonic": compute_calibration_metrics([iso.predict(s) for s in scores], y),
            "conformal_90_coverage": round(
                sum(abs(yi - pi) <= conf_q for pi, yi in zip(raw_p, y, strict=True)) / len(y), 4
            ),
            "conformal_q": round(conf_q, 4),
        }

    # Verify fail-closed degradation on stale/contradictory/OOD inputs.
    degrade = {
        "none_calibrator": safe_calibrated_confidence(5.0, None)["status"],
        "stale": safe_calibrated_confidence(5.0, platt, has_stale=True)["status"],
        "contradictory": safe_calibrated_confidence(5.0, platt, has_contradiction=True)["status"],
        "corrupted": safe_calibrated_confidence(5.0, platt, has_corrupted=True)["status"],
        "ood_high": safe_calibrated_confidence(5.0, platt, ood_score=0.90)["status"],
        "missing_primary_degraded": safe_calibrated_confidence(5.0, platt, has_missing_primary=True)["status"],
    }
    return {
        "in_distribution_eval": _eval_all(sc_ev, rp_ev, y_ev),
        "shifted_eval": _eval_all(sc_sh, rp_sh, y_sh),
        "degradation_controls": degrade,
    }


def run_all() -> dict[str, Any]:
    seeds = _load_seeds()
    t_start = time.perf_counter()

    def _step(label: str, fn: Any) -> Any:
        ts = time.perf_counter()
        out = fn()
        print(f"[genesis9] {label} done in {time.perf_counter() - ts:.2f}s", flush=True)
        return out

    report: dict[str, Any] = {"protocol": "opsblaze-genesis-ix-v1"}
    report["scm_mech_v2"] = _step("scm_mech_v2", lambda: run_scm_benchmark(seeds["mech_v2"], stress=False))
    report["scm_stress_v2"] = _step("scm_stress_v2", lambda: run_scm_benchmark(seeds["mech_stress_v2"], stress=True))
    report["latent_v1"] = _step("latent_v1", lambda: run_latent_benchmark(seeds["latent_v1"]))
    report["banking_eval_v2"] = _step("banking_eval_v2", lambda: run_domain_benchmark(seeds["bank_eval_v2"], "banking"))
    report["telecom_eval_v2"] = _step("telecom_eval_v2", lambda: run_domain_benchmark(seeds["tel_eval_v2"], "telecom"))
    report["onset_forecast_ix"] = _step("onset_forecast_ix", run_onset_forecast_benchmark)
    tracemalloc.start()
    report["calibration_ix"] = _step("calibration_ix", lambda: run_calibration_benchmark(seeds["cal_fit_v1"], seeds["cal_eval_v1"]))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report["total_wall_seconds"] = round(time.perf_counter() - t_start, 2)
    report["peak_traced_bytes_calibration"] = peak
    out_path = CACHE / "genesis9_suite_results.json"
    out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_all()
    print("=== SCM mech_v2 (fixed per-system weights, n=1152) ===")
    for m, blk in rep["scm_mech_v2"]["summary"].items():
        ov = blk["overall"]
        print(f"  {m:16s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) P={ov['precision']} R={ov['recall']} F1={ov['f1']} fnull={ov['false_null']}/{ov['null_n']} lat={ov['latent_hits']}/{ov['latent_n']} cpu={ov['cpu_seconds']:.2f}s")
    print("=== SCM stress_v2 (10sd, 3-root, drift, heavy_tail_ar, n=768) ===")
    for m, blk in rep["scm_stress_v2"]["summary"].items():
        ov = blk["overall"]
        print(f"  {m:16s} exact={ov['exact']:4d}/{ov['n']} ({ov['exact_rate']:.4f}) P={ov['precision']} R={ov['recall']} F1={ov['f1']} fnull={ov['false_null']}/{ov['null_n']} cpu={ov['cpu_seconds']:.2f}s")
    print("=== Latent v1 ===")
    print("  continuous PAG:", rep["latent_v1"]["continuous_pag_latent_recovery"])
    print("  discrete 6-class:", {k: v for k, v in rep["latent_v1"]["discrete_6class"].items() if k != "by_class"})
    for dom in ("banking_eval_v2", "telecom_eval_v2"):
        b = rep[dom]
        print(f"=== {dom} (n={b['domain_model']['n']}) ===")
        for k in ("domain_model", "causal_engine_g9"):
            ov = b[k]
            print(f"  {k:18s} exact={ov['exact']:3d}/{ov['n']} ({ov['exact_rate']:.4f}) F1={ov['f1']} fc={ov['fc']}")
    print("=== RIPE Atlas Onset (y[t]==0 -> any outage in (t, t+h]) ===")
    for hk, blk in rep["onset_forecast_ix"]["ripe_atlas_regime_test"].items():
        print(f"  h={hk:4s} (n={blk['onset']['persistence']['n']}, pos={blk['onset']['persistence']['positives']})")
        for m in ("trailing_prevalence", "sticky_hmm", "survival_hazard", "onset_logistic", "evt_tail_risk", "regime_ensemble"):
            r = blk["onset"][m]
            print(f"    {m:20s} Brier={r['brier']:.5f} BSS={r['bss_vs_base_rate']} ECE={r['ece_10bin']:.5f} PR-AUC={r['pr_auc']} miss={r['missed_onsets']}/{r['total_onsets']} lead={r['mean_warning_lead_min']}m")
    print("=== Calibration (in-dist eval) ===")
    for m in ("raw_heuristic", "platt", "temperature", "beta", "isotonic"):
        r = rep["calibration_ix"]["in_distribution_eval"][m]
        print(f"  {m:16s} Brier={r['brier']:.5f} NLL={r['nll']:.5f} ECE={r['ece']:.5f} ACE={r['ace']:.5f} hi_err={r['incorrect_high_conf_rate']:.4f}")
    print("  conformal_90_cov:", rep["calibration_ix"]["in_distribution_eval"]["conformal_90_coverage"])
    print("  degradation:", rep["calibration_ix"]["degradation_controls"])
    print(f"TOTAL wall={rep['total_wall_seconds']}s cal_peak_mem={rep['peak_traced_bytes_calibration']}B")
