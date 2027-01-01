"""Genesis X unit, mathematical invariant, and adversarial qualification tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from backend.investigator.calibration import (
    adaptive_conformal_threshold,
    fit_calibration_ensemble,
    fit_shift_aware_beta,
    fit_venn_abers,
    group_conformal_thresholds,
    safe_calibrated_confidence,
)
from backend.investigator.causal_engine import analyze_operational_evidence, run_bayesian_investigation
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.latent_discovery import discover_latent_pag
from backend.investigator.predictive_engine import _BetaBernoulliBOCPD, _evaluate_regime_stream, predict_incident_risks
from backend.investigator.runtime_causal import build_runtime_enrichment_summary
from backend.investigator.scm_solver import fit_scm_models, localize_scm, summarize_scm_diagnostics

NOW = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)


def _rec(kind, svc, *, age=2, availability="OBSERVED", **payload):
    return build_evidence_record(
        source_kind=kind, source_id=kind, target_service=svc,
        observed_at=NOW - timedelta(seconds=age), ingested_at=NOW,
        availability=availability, payload=payload,
    )


def test_bma_scm_incremental_fit_and_pip_suppress_extreme_parent_ghost():
    rng = np.random.default_rng(2026101)
    edges = [(0, 1), (1, 2), (0, 3), (3, 4)]
    w = np.zeros((5, 5))
    w[0, 1], w[1, 2], w[0, 3], w[3, 4] = 0.85, -0.75, 0.90, 0.80

    def sim(n_rows, shift=(), mag=0.0):
        noise = rng.normal(0.0, 0.55, size=(n_rows, 5))
        for idx in shift:
            noise[:, idx] += mag
        x = np.zeros((n_rows, 5))
        for t in range(n_rows):
            for j in range(5):
                x[t, j] = noise[t, j] + sum(w[u, j] * x[t, u] for u, v in edges if v == j)
        return x

    fit = sim(240)
    cal = np.stack([sim(24) for _ in range(39)])
    fitted = fit_scm_models(fit, edges)
    r_one = localize_scm(fit, cal, sim(24, (0,), 7.0), edges, mode="bma_conformal", fitted=fitted)
    r_two = localize_scm(fit, cal, sim(24, (0, 3), 5.0), edges, mode="bma_pip", fitted=fitted)
    r_null = localize_scm(fit, cal, sim(24), edges, mode="bma_conformal", fitted=fitted)
    assert r_one.selected == (0,)
    assert r_two.selected == (0, 3)
    assert r_null.selected == ()
    assert len(r_two.posterior_inclusion_probs) == 5
    assert r_two.posterior_inclusion_probs[0] > 0.5 and r_two.posterior_inclusion_probs[3] > 0.5
    diag = summarize_scm_diagnostics(r_two)
    assert diag["solver_variant"] == "bma_pip" and "model_weights" in diag


def test_bma_scm_latent_mild_and_delayed_detection():
    rng = np.random.default_rng(7711)
    n = 400
    # Monotone nonlinear latent confounder
    u = rng.normal(0, 1.2, n)
    rx = np.tanh(u) + rng.normal(0, 0.2, n)
    ry = np.sign(u) * (np.abs(u) ** 2.2) + rng.normal(0, 0.2, n)
    rw = rng.normal(0, 0.5, n)
    pag_nl = discover_latent_pag(np.column_stack([rx, ry, rw]), ["x", "y", "w"], known_residuals=np.column_stack([rx, ry, rw]))
    assert ("x", "y") in pag_nl.bidirected_latent_edges
    assert pag_nl.ambiguity_status == "LATENT_CONFOUNDING_DETECTED"
    assert pag_nl.low_rank_eigen_excess > 0.0

    # Time-delayed latent confounder U[t] -> X[t], U[t-1] -> Y[t]
    u2 = rng.normal(0, 1.0, n)
    dx = u2 + rng.normal(0, 0.3, n)
    dy = np.concatenate([[0.0], u2[:-1]]) + rng.normal(0, 0.3, n)
    dw = rng.normal(0, 0.5, n)
    pag_dl = discover_latent_pag(np.column_stack([dx, dy, dw]), ["x", "y", "w"], known_residuals=np.column_stack([dx, dy, dw]), max_lag=2)
    assert any(e[:2] == ("x", "y") and abs(e[2]) == 1 for e in pag_dl.delayed_latent_edges)


def test_predictive_bocpd_and_strict_in_horizon_lead_time_audit():
    bocpd = _BetaBernoulliBOCPD()
    p_low = bocpd.predict_one_step()
    for _ in range(10):
        bocpd.update(1)
    assert bocpd.predict_one_step() > p_low

    # Bursty series with clear clusters: check strict in-horizon lead <= horizon_minutes!
    row = np.array([0.0] * 60 + ([0.5, 0.0, 0.0, 0.5, 0.0, 0.5, 0.0, 0.0] * 8) + [0.0] * 40, dtype=float)[None, :]
    res = _evaluate_regime_stream(row, [0], 1, event_threshold=0.10, eval_start=40, period_slots=288, step_minutes=5)
    assert res["lead_time_audit"] == "STRICT_IN_HORIZON_1_TO_H_ONLY"
    for m, stats in res["onset"].items():
        lead = stats.get("mean_in_horizon_lead_min")
        assert lead is None or lead <= 5.0, f"{m} credited lead {lead} > 5.0m horizon!"
        assert "extended_2h_episode_recall" in stats
        assert "at_fixed_thr_010" in stats

    risk = predict_incident_risks(row[0].tolist(), event_threshold=0.10, step_minutes=5, horizons=(1, 3))
    assert risk["lead_time_audit"] == "STRICT_IN_HORIZON_1_TO_H_ONLY"
    assert risk["promotion_eligible"] is False and risk["effect_authorized"] is False


def test_calibration_venn_abers_shift_beta_ensemble_and_aci():
    rng = np.random.default_rng(1234)
    scores = rng.normal(3.0, 2.0, size=300)
    raw_p = 1.0 / (1.0 + np.exp(-1.5 * (scores - 2.8)))
    y = (rng.uniform(0, 1, size=300) < (1.0 / (1.0 + np.exp(-0.9 * (scores - 3.0))))).astype(int)
    sh_p = 1.0 / (1.0 + np.exp(-1.5 * (scores + 1.0 - 2.8)))

    va = fit_venn_abers(scores.tolist(), y.tolist())
    pt, lo, hi = va.predict_interval(3.0)
    assert 0.0 < lo <= pt <= hi < 1.0

    bsh = fit_shift_aware_beta(raw_p.tolist(), y.tolist(), target_probs=sh_p.tolist())
    assert bsh.method == "shift_aware_beta"

    ens = fit_calibration_ensemble(scores.tolist(), raw_p.tolist(), y.tolist(), target_probs=sh_p.tolist())
    assert abs(sum(ens.weights) - 1.0) < 0.01
    out_va = safe_calibrated_confidence(3.0, va)
    assert "probability_interval" in out_va and "epistemic_uncertainty" in out_va and "aleatoric_variance" in out_va
    out_ens = safe_calibrated_confidence(3.0, ens)
    assert out_ens["status"] == "CALIBRATED" and out_ens["epistemic_uncertainty"] >= 0.0

    q_aci, cov_aci = adaptive_conformal_threshold([bsh.predict(p) for p in raw_p.tolist()], y.tolist(), alpha=0.10)
    assert 0.0 <= q_aci <= 1.0 and 0.70 <= cov_aci <= 1.0
    small_groups = {"a": [0.1, 0.2, 0.3], "b": [0.2, 0.4, 0.5]}
    # Three observations cannot yield the requested generic 90% rank.
    with pytest.raises(ValueError, match="insufficient calibration support"):
        group_conformal_thresholds(small_groups, alpha=0.10)
    # Here the caller explicitly knows these are binary probability residuals.
    gq = group_conformal_thresholds(small_groups, alpha=0.10, score_upper_bound=1.0)
    assert gq == {"a": 1.0, "b": 1.0}

    with pytest.raises(ValueError):
        fit_venn_abers([0.1] * 10, [0, 1] * 5)
    with pytest.raises(ValueError):
        adaptive_conformal_threshold([0.1] * 5, [0] * 5)


def test_generalized_adaptive_custom_costs_stopping_cert_and_runtime_gate():
    menu = {
        "service_health": [
            _rec("service_health", "gw", healthy=False, status_code=502),
            _rec("service_health", "cfgsvc", healthy=False, status_code=503),
        ],
        "service_dependencies": [_rec("service_dependencies", "gw", edges=[["gw", "cfgsvc"]])],
        "deployment_config_change": [_rec("deployment_config_change", "cfgsvc", config_mismatch=True)],
        "postgresql_observation": [_rec("postgresql_observation", "cfgsvc", reachable=True, contended=False)],
    }
    res = run_bayesian_investigation(
        available_probes=menu,
        max_probes=4,
        max_cost_units=5,
        probe_costs={"service_health": 1, "service_dependencies": 1, "deployment_config_change": 1, "postgresql_observation": 5},
        now=NOW,
    )
    cert = res["stopping_certificate"]
    assert cert["certificate_kind"] == "NO_AFFORDABLE_DISCRIMINATOR"
    assert cert["cost_used"] == 3 and cert["cost_saved_vs_exhaustive"] == 5

    # When no affordable unprobed witness remains and all degraded services are directly corroborated:
    res_clean = run_bayesian_investigation(
        available_probes={k: v for k, v in menu.items() if k != "postgresql_observation"},
        max_probes=4,
        max_cost_units=5,
        probe_costs={"service_health": 1, "service_dependencies": 1, "deployment_config_change": 1},
        now=NOW,
    )
    assert res_clean["stopping_certificate"]["cost_used"] == 3

    # Runtime enrichment gate stays disabled by default and non-executing when opted in.
    rep = analyze_operational_evidence(
        menu["service_health"] + menu["service_dependencies"] + menu["deployment_config_change"],
        now=NOW,
    )
    off = build_runtime_enrichment_summary(rep, tenant_id="t1", incident_id="i1")
    assert off == {"enabled": False, "auto_execute": False, "promotion_eligible": False}
    on = build_runtime_enrichment_summary(rep, tenant_id="t1", incident_id="i1", enable_g10_enrichment=True)
    assert on["enabled"] is True and on["recovery_plan_decision"] == "READY_FOR_APPROVAL"
    assert on["auto_execute"] is False and on["promotion_eligible"] is False
