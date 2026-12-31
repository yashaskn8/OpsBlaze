"""Genesis XI targeted unit & adversarial tests (Student-t BMA, latent suppression,
non-myopic knapsack VOI, shift-aware Venn-Abers, prior shift EM, runtime SCM hook).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from backend.investigator.calibration import (
    adapt_prior_shift,
    compute_calibration_metrics,
    fit_shift_aware_venn_abers,
    safe_calibrated_confidence,
)
from backend.investigator.causal_engine import analyze_operational_evidence, run_bayesian_investigation
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.runtime_causal import build_runtime_enrichment_summary
from backend.investigator.scm_solver import fit_scm_models, localize_scm, summarize_scm_diagnostics

NOW = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)


def _rec(kind, svc, *, age=2, availability="OBSERVED", **payload):
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc,
        observed_at=NOW - timedelta(seconds=age), ingested_at=NOW,
        availability=availability, payload=payload,
    )


def test_student_t_bma_recovers_heavy_tail_and_suppresses_confounded_roots():
    rng = np.random.default_rng(2026111)
    edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
    w = np.zeros((6, 6))
    for u, v in edges:
        w[u, v] = 0.65

    def sim(n_rows, shift=(), mag=0.0, latent=False, t_df=4.0):
        noise = rng.standard_t(df=t_df, size=(n_rows, 6)) * 0.55
        for t in range(1, n_rows):
            noise[t] += 0.55 * noise[t - 1]
        for idx in shift:
            noise[:, idx] += mag
        if latent:
            z = rng.normal(2.8, 0.85, size=n_rows)
            noise[:, 2] += z
            noise[:, 5] += z
        x = np.zeros((n_rows, 6))
        for t in range(n_rows):
            for j in range(6):
                x[t, j] = np.clip(noise[t, j] + sum(w[u, j] * x[t, u] for u, v in edges if v == j), -40.0, 40.0)
        return x

    fit = sim(240)
    cal = np.stack([sim(24) for _ in range(39)])
    scm = fit_scm_models(fit, edges)
    assert all(m.nu < 15.0 for m in scm.best_models)

    r_dual = localize_scm(fit, cal, sim(24, (0, 3), 3.4), edges, mode="bma_student_t", alpha=0.025, fitted=scm, suppress_confounded_roots=True)
    assert r_dual.selected == (0, 3) and r_dual.confounded_candidates == ()

    r_lat = localize_scm(fit, cal, sim(24, (), latent=True), edges, mode="bma_student_t", alpha=0.025, fitted=scm, suppress_confounded_roots=True)
    assert r_lat.shared_driver_possible is True
    assert r_lat.selected == () and set(r_lat.confounded_candidates) == {2, 5}
    diag = summarize_scm_diagnostics(r_lat)
    assert diag["confounded_candidates"] == [2, 5] and diag["credible_root_sets"][0]["roots"] == []


def test_nonmyopic_knapsack_voi_avoids_stranding_expensive_hinted_probe():
    menu = {
        "service_health": [
            _rec("service_health", "gw", healthy=False, status_code=502),
            _rec("service_health", "db", healthy=False, status_code=503, body_fields={"database": "contended"}),
            _rec("service_health", "dns", healthy=False, status_code=503, body_fields={"error": "dns servfail"}),
        ],
        "service_dependencies": [_rec("service_dependencies", "gw", edges=[["gw", "db"], ["gw", "dns"]])],
        "postgresql_observation": [_rec("postgresql_observation", "db", reachable=True, ungranted_locks=7)],
        "application_logs": [_rec("application_logs", "dns", total_lines=100, error_count=20, error_ratio=0.2, error_categories={"dns_servfail": 20})],
        "deployment_config_change": [_rec("deployment_config_change", "ok", config_mismatch=False)],
        "resource_queue_metrics": [_rec("resource_queue_metrics", "ok", saturated=False)],
    }
    res = run_bayesian_investigation(
        available_probes=menu, max_probes=6, max_cost_units=9,
        probe_costs={"service_health": 1, "service_dependencies": 1, "deployment_config_change": 1, "resource_queue_metrics": 2, "application_logs": 2, "postgresql_observation": 4},
        now=NOW,
    )
    assert res["report"].decision == "RECOMMEND_RECOVERY"
    preds = {(r["service"], r["fault_class"]) for r in res["report"].root_causes}
    assert ("db", "database_contention") in preds and ("dns", "dns_failure") in preds
    assert res["probe_cost_units"] <= 9  # Strictly within heterogeneous budget 9 (both roots corroborated!)


def test_shift_aware_venn_abers_prior_shift_and_runtime_scm_gate():
    rng = np.random.default_rng(42)
    sc_f = rng.normal(3.0, 2.0, size=200)
    y_f = (rng.uniform(0, 1, size=200) < (1.0 / (1.0 + np.exp(-0.9 * (sc_f - 3.0))))).astype(int)
    sc_t = rng.normal(4.2, 2.0, size=200)
    va_sh = fit_shift_aware_venn_abers(sc_f.tolist(), y_f.tolist(), target_scores=sc_t.tolist())
    out = safe_calibrated_confidence(4.0, va_sh)
    assert out["status"] == "CALIBRATED" and out["method"] == "shift_aware_venn_abers"

    adapted = adapt_prior_shift([0.2, 0.5, 0.8] * 10, source_prior=0.5, target_probs=[0.75] * 30)
    assert adapted[1] > 0.5 and all(0.0 < p < 1.0 for p in adapted)
    m = compute_calibration_metrics([va_sh.predict(s) for s in sc_f.tolist()], y_f.tolist())
    assert 0.0 <= m["ece"] <= 1.0

    # Runtime enrichment with invalid scm_mode raises ValueError; bad scm_inputs fails closed cleanly.
    rep = analyze_operational_evidence([_rec("service_health", "ok", healthy=True, status_code=200)], now=NOW)
    with pytest.raises(ValueError):
        build_runtime_enrichment_summary(rep, tenant_id="t1", incident_id="i1", scm_mode="bad")  # type: ignore[arg-type]
    isolated = build_runtime_enrichment_summary(rep, tenant_id="t1", incident_id="i1", scm_mode="bma_student_t", scm_inputs={})
    assert isolated["scm_diagnostics"]["status"] == "FALLBACK_ERROR"
    assert isolated["auto_execute"] is False and isolated["promotion_eligible"] is False
