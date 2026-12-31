"""Focused unit and safety tests for Genesis XII intelligence upgrades."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from backend.investigator import causal_engine as ce
from backend.investigator.calibration import adapt_prior_shift, compute_calibration_metrics, fit_beta
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, build_evidence_record
from backend.investigator.latent_discovery import discover_latent_pag
from backend.investigator.scm_solver import fit_scm_models, localize_scm, summarize_scm_diagnostics
from scripts.genesis12_openrca_ingest import _ingest_csv_into_series


def _sim_confounded(seed: int, *, latent: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int]]]:
    rng = np.random.default_rng(seed)
    edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]

    def _draw(n: int, roots: tuple[int, ...] = (), lat: bool = False) -> np.ndarray:
        x = np.zeros((n, 6), dtype=float)
        u = rng.normal(0.0, 1.0, n) if lat else np.zeros(n, dtype=float)
        for j in (0, 1, 2, 3, 4, 5):
            e = rng.normal(0.0, 0.5, n)
            if j == 1:
                x[:, j] = 0.7 * x[:, 0] + e
            elif j == 2:
                x[:, j] = 0.7 * x[:, 1] + e + (2.5 + 1.3 * u if lat else 0.0)
            elif j == 3:
                x[:, j] = 0.65 * x[:, 0] + e
            elif j == 4:
                x[:, j] = 0.7 * x[:, 3] + e
            elif j == 5:
                x[:, j] = 0.7 * x[:, 4] + e + (2.5 + 1.3 * u if lat else 0.0)
            else:
                x[:, j] = e
            if j in roots:
                x[:, j] += 3.5
        return x

    fit = _draw(240)
    cal = np.stack([_draw(24) for _ in range(39)])
    obs = _draw(24, roots=() if latent else (2, 5), lat=latent)
    return fit, cal, obs, edges


def test_scm_three_tier_identifiability_gate_withholds_confounded_pair() -> None:
    fit, cal, obs, edges = _sim_confounded(42, latent=True)
    res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True)
    assert res.anomaly_nodes == (2, 5)
    assert res.selected == ()
    assert res.confounded_candidates == (2, 5)
    assert res.identifiability_status == "AMBIGUOUS_LATENT_CONFOUNDING"
    assert res.latent_bayes_factors
    assert res.latent_bayes_factors[0]["log_bf_latent_vs_indep"] >= math.log(3.0)
    assert len(res.plausible_hypotheses) == 2
    assert res.required_discriminating_evidence
    summary = summarize_scm_diagnostics(res)
    assert summary["identifiability_status"] == "AMBIGUOUS_LATENT_CONFOUNDING"
    assert summary["selected_nodes"] == []
    assert summary["anomaly_nodes"] == [2, 5]


def test_scm_gate_preserves_clean_simultaneous_independent_faults() -> None:
    fit, cal, obs, edges = _sim_confounded(7, latent=False)
    scm = fit_scm_models(fit, edges)
    res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, fitted=scm, suppress_confounded_roots=True)
    assert res.selected == (2, 5)
    assert res.identifiability_status == "IDENTIFIABLE"
    assert res.confounded_candidates == ()


def test_scm_gate_applies_bonferroni_on_triple_co_selected_nodes() -> None:
    fit, cal, obs, edges = _sim_confounded(99, latent=False)
    # Propagate root-0 intervention downstream to nodes 1, 2, 3, 4, 5 so only {0, 2, 5} are roots!
    obs[:, 0] += 3.5
    obs[:, 1] += 0.7 * 3.5
    obs[:, 2] += 0.49 * 3.5
    obs[:, 3] += 0.65 * 3.5
    obs[:, 4] += 0.7 * 0.65 * 3.5
    obs[:, 5] += 0.49 * 0.65 * 3.5
    res = localize_scm(fit, cal, obs, edges, mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True)
    assert set(res.selected) == {0, 2, 5}
    assert res.identifiability_status == "IDENTIFIABLE"


def test_latent_discovery_two_half_concordance_catches_mild_and_rejects_null() -> None:
    rng = np.random.default_rng(12345)
    n = 400
    u = rng.normal(0.0, 0.65, n)
    m_lat = np.column_stack([u + rng.normal(0.0, 0.85, n), u + rng.normal(0.0, 0.85, n), rng.normal(0.0, 1.0, n)])
    p_lat = discover_latent_pag(m_lat, ["x", "y", "w"], known_residuals=m_lat)
    assert ("x", "y") in p_lat.bidirected_latent_edges
    assert not any("w" in e for e in p_lat.bidirected_latent_edges)

    m_null = rng.normal(0.0, 1.0, (n, 3))
    p_null = discover_latent_pag(m_null, ["x", "y", "w"], known_residuals=m_null)
    assert not p_null.bidirected_latent_edges
    assert not p_null.delayed_latent_edges


def _mk_rec(kind: EvidenceSourceKind, svc: str, now: datetime, **payload: object) -> OperationalEvidenceRecord:
    return build_evidence_record(
        source_kind=kind,
        source_id=kind,
        target_service=svc,
        evidence_id=f"t12-{kind}-{svc}-{len(json.dumps(payload, default=str))}",
        availability="OBSERVED",
        observed_at=now - timedelta(seconds=2),
        ingested_at=now,
        payload=dict(payload),
    )


def test_contingent_belief_dp_respects_custom_costs_and_resolves_hinted_dual_fault() -> None:
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    H: EvidenceSourceKind = "service_health"
    D: EvidenceSourceKind = "service_dependencies"
    P: EvidenceSourceKind = "postgresql_observation"
    Q: EvidenceSourceKind = "resource_queue_metrics"
    C: EvidenceSourceKind = "deployment_config_change"
    L: EvidenceSourceKind = "application_logs"
    costs: dict[EvidenceSourceKind, int] = {H: 1, D: 1, C: 1, Q: 2, L: 2, P: 4}
    menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {
        H: [
            _mk_rec(H, "gw", now, healthy=False, status_code=502),
            _mk_rec(H, "db", now, healthy=False, status_code=503, body_fields={"database": "contended"}),
            _mk_rec(H, "dns-svc", now, healthy=False, status_code=503, body_fields={"error": "dns servfail"}),
        ],
        D: [_mk_rec(D, "gw", now, edges=[["gw", "db"], ["gw", "dns-svc"]])],
        P: [_mk_rec(P, "db", now, reachable=True, ungranted_locks=6)],
        L: [_mk_rec(L, "dns-svc", now, total_lines=100, error_count=20, error_ratio=0.2, error_categories={"dns_servfail": 20})],
        Q: [_mk_rec(Q, "ok", now, saturated=False)],
        C: [_mk_rec(C, "ok", now, config_mismatch=False)],
    }
    res = ce.run_bayesian_investigation(available_probes=menu, max_probes=6, max_cost_units=9, now=now, probe_costs=costs)
    used_cost = sum(costs[k] for k in res["probed_kinds"])
    assert used_cost <= 9
    assert P in res["probed_kinds"] and L in res["probed_kinds"]
    pred = {(r["service"], r["fault_class"]) for r in res["report"].root_causes}
    assert pred == {("db", "database_contention"), ("dns-svc", "dns_failure")}


def test_openrca_csv_schema_parser_supports_app_and_container_schemas(tmp_path: Path) -> None:
    app_p = tmp_path / "metric_app.csv"
    app_p.write_text("timestamp,rr,sr,cnt,mrt,tc\n1614873840,99.5,100.0,14,120.5,SvcA\n", encoding="utf-8")
    cont_p = tmp_path / "metric_container.csv"
    cont_p.write_text("itemid,name,bomc_id,timestamp,value,cmdb_id\n1,cpu_util,b1,1614873840000,82.1,NodeB\n", encoding="utf-8")
    series: dict[tuple[str, str], list[tuple[int, float]]] = {}
    from collections import defaultdict

    sd: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list, series)
    kept_a = _ingest_csv_into_series(app_p, sd, 1614873000.0, 1614874000.0)
    kept_c = _ingest_csv_into_series(cont_p, sd, 1614873000.0, 1614874000.0)
    assert kept_a == 4 and kept_c == 1
    assert sd[("SvcA", "mrt")] == [(1614873840, 120.5)]
    assert sd[("NodeB", "cpu_util")] == [(1614873840, 82.1)]


def test_adapt_prior_shift_recovers_true_unlabeled_label_shift() -> None:
    def _gen(seed: int, n: int, pi1: float) -> tuple[list[float], list[int]]:
        rng = np.random.default_rng(seed)
        y = (rng.uniform(0.0, 1.0, n) < pi1).astype(int)
        x = np.where(y == 1, rng.normal(5.0, 1.5, n), rng.normal(2.0, 1.5, n))
        p = 1.0 / (1.0 + np.exp(-((3.0 / 2.25) * (x - 3.5))))
        return p.tolist(), y.tolist()

    rp_f, y_f = _gen(10, 1000, 0.50)
    beta = fit_beta(rp_f, y_f)
    rp_t, y_t = _gen(20, 1000, 0.80)
    raw = [beta.predict(p) for p in rp_t]
    adj = adapt_prior_shift(raw, source_prior=sum(y_f) / len(y_f), target_probs=raw)
    m_raw = compute_calibration_metrics(raw, y_t)
    m_adj = compute_calibration_metrics(adj, y_t)
    assert m_raw["ece"] > 0.10
    assert m_adj["ece"] < 0.03
    assert m_adj["brier"] < m_raw["brier"]
