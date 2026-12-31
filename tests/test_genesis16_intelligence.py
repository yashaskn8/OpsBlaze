"""Genesis XVI tests: multi-lag VAR(p), normal-history latent factors, 6-state belief investigator, and downstream competing-graph checks."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pytest

from backend.investigator import belief_investigator as bi
from backend.investigator.evidence_model import OperationalEvidenceRecord, build_evidence_record
from backend.investigator.multimodal_fusion import fuse_multimodal_evidence
from backend.investigator.scm_solver import fit_scm_models, localize_scm
from backend.investigator.temporal_latent import discover_multilag_edges, discover_normal_latent_factors
from backend.investigator.topology_inference import infer_topology_hypotheses

NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)


def _rec(kind: str, svc: str, eid: str, *, availability: str = "OBSERVED", **payload: Any) -> OperationalEvidenceRecord:
    return build_evidence_record(
        source_kind=kind,  # type: ignore[arg-type]
        source_id=kind,
        target_service=svc,
        evidence_id=eid,
        availability=availability,  # type: ignore[arg-type]
        observed_at=NOW - timedelta(seconds=2),
        ingested_at=NOW,
        payload=payload,
    )


def test_multilag_discovers_lag2_lag3_lag5_feedback_missing_irregular_and_nonlinear() -> None:
    rng = np.random.default_rng(1610)
    # 1. Pure lag-2
    x2 = rng.normal(size=(320, 5))
    for t in range(2, 320):
        x2[t, 1] += 0.72 * x2[t - 2, 0]
    r2 = discover_multilag_edges(x2, max_lag=6)
    assert (0, 1) in r2.lagged_edges
    assert 2 in r2.edge_lags[(0, 1)]

    # 2. Pure lag-5
    x5 = rng.normal(size=(340, 5))
    for t in range(5, 340):
        x5[t, 3] += 0.70 * x5[t - 5, 1]
    r5 = discover_multilag_edges(x5, max_lag=6)
    assert (1, 3) in r5.lagged_edges
    assert 5 in r5.edge_lags[(1, 3)]

    # 3. Missing 8% NaN masked cleanly
    xn = x2.copy()
    xn[rng.random(xn.shape) < 0.08] = np.nan
    rn = discover_multilag_edges(xn, max_lag=6)
    assert rn.missing_rows_masked > 0
    assert (0, 1) in rn.lagged_edges

    # 4. Irregular timestamps binned safely
    n = 360
    xi = rng.normal(size=(n, 4))
    for t in range(2, n):
        xi[t, 1] += 0.75 * xi[t - 2, 0]
    ts = np.arange(n, dtype=float) * 10.0 + rng.uniform(-1.5, 1.5, n)
    keep = np.sort(rng.choice(n, size=310, replace=False))
    ri = discover_multilag_edges(xi[keep], max_lag=6, timestamps=ts[keep])
    assert ri.used_irregular_binning is True
    assert (0, 1) in ri.lagged_edges

    # 5. Feedback loop
    xf = rng.normal(size=(320, 4))
    for t in range(1, 320):
        xf[t, 0] += 0.40 * xf[t - 1, 0] + 0.48 * xf[t - 1, 1]
        xf[t, 1] += 0.40 * xf[t - 1, 1] + 0.48 * xf[t - 1, 0]
    rf = discover_multilag_edges(xf, max_lag=6)
    assert (0, 1) in rf.feedback_pairs

    # 6. Nonlinear delayed quadratic effect (opt-in check_nonlinear=True)
    xnl = rng.normal(size=(340, 4))
    for t in range(2, 340):
        xnl[t, 2] += 0.60 * (xnl[t - 2, 0] ** 2 - 1.0)
    rnl = discover_multilag_edges(xnl, max_lag=6, check_nonlinear=True)
    assert (0, 2) in rnl.lagged_edges

    # 7. Null i.i.d. produces zero false lagged edges
    r0 = discover_multilag_edges(rng.normal(size=(320, 5)), max_lag=6)
    assert r0.lagged_edges == ()
    assert r0.feedback_pairs == ()


def test_normal_latent_factor_distinguishes_confounders_from_clean_dag_triangle() -> None:
    rng = np.random.default_rng(1620)
    # 3-node absorbed confounder clique -> EQUIV_CLIQUE_OR_LATENT + bidirected edges
    u = rng.normal(size=(340, 1))
    x3 = rng.normal(size=(340, 5)) * 0.45
    for j in (0, 1, 2):
        x3[:, j] += 1.45 * u[:, 0]
    tp3 = infer_topology_hypotheses(x3, None, [])
    assert tp3.latent_factor_groups
    assert tp3.latent_factor_groups[0]["confounder_status"] == "EQUIV_CLIQUE_OR_LATENT"
    assert tp3.bidirected_edges

    # 4-node factor passing vanishing tetrads -> LIKELY_LATENT_FACTOR
    u4 = rng.normal(size=(360, 1))
    x4 = rng.normal(size=(360, 6)) * 0.45
    for j in (0, 1, 2, 3):
        x4[:, j] += 1.4 * u4[:, 0]
    adj4 = [{1, 2, 3}, {0, 2, 3}, {0, 1, 3}, {0, 1, 2}, set(), set()]
    lat4 = discover_normal_latent_factors(x4, adj4, set())
    assert any(g.confounder_status == "LIKELY_LATENT_FACTOR" and set(g.nodes) == {0, 1, 2, 3} for g in lat4.latent_factor_groups)

    # Clean asymmetric DAG triangle MUST NOT be falsely flagged as latent factor!
    xt = rng.normal(size=(340, 5))
    xt[:, 1] += 0.72 * xt[:, 0]
    xt[:, 2] += 0.55 * xt[:, 0] - 0.68 * xt[:, 1]
    adjt = [{1, 2}, {0, 2}, {0, 1}, set(), set()]
    dagt = {(0, 1), (0, 2), (1, 2)}
    latt = discover_normal_latent_factors(xt, adjt, dagt)
    assert not latt.latent_factor_groups
    assert not latt.bidirected_edges


def test_belief_state_investigator_tracks_6_states_and_penalizes_misleading_hints() -> None:
    # Mixture reliability caps optimism and penalizes contradictions immediately!
    r0, p0 = bi._mixture_hint_reliability(0.0, 0.0)
    r_hit, p_hit = bi._mixture_hint_reliability(5.0, 0.0)  # capped net hits
    r_bad, _p_bad = bi._mixture_hint_reliability(2.0, 1.0)
    _r_worse, p_worse = bi._mixture_hint_reliability(1.0, 2.0)
    assert p_hit > p0
    assert r_hit <= 0.72
    assert r_bad < r0 and r_bad <= 0.36
    assert p_worse < p0

    # End-to-end misleading hint + UNAVAILABLE probe -> distinct observation_states!
    menu: dict[Any, list[OperationalEvidenceRecord]] = {
        "service_health": [
            _rec("service_health", "gw", "h-gw", healthy=False, status_code=502),
            _rec("service_health", "a", "h-a", healthy=False, status_code=503, body_fields={"error": "queue overload"}),
            _rec("service_health", "b", "h-b", healthy=False, status_code=503),
        ],
        "service_dependencies": [_rec("service_dependencies", "gw", "d-0", edges=[["gw", "a"], ["gw", "b"]])],
        "resource_queue_metrics": [_rec("resource_queue_metrics", "a", "q-a", saturated=False)],
        "postgresql_observation": [_rec("postgresql_observation", "a", "p-a", reachable=True, ungranted_locks=6)],
        "deployment_config_change": [_rec("deployment_config_change", "b", "c-b", availability="UNAVAILABLE")],
        "application_logs": [_rec("application_logs", "b", "l-b", total_lines=50, error_count=0, error_ratio=0.0, error_categories={})],
    }
    costs = {k: 1 for k in menu}
    out = bi.run_belief_state_investigation(available_probes=menu, probe_costs=costs, max_probes=4, max_cost_units=4, now=NOW)
    assert out["probe_cost_units"] <= 4
    assert out["observation_states"]["resource_queue_metrics"]["a"] == "MISLEADING_HINT"
    assert out["hint_contradictions"] >= 1.0
    assert out["certification_status"] in {"CERTIFIED_DIRECT", "PARTIALLY_CERTIFIED_DIRECT", "ABSTAINED", "TENTATIVE_UNCORROBORATED"}

    # Invalid budget/price rejected before reading evidence!
    with pytest.raises(ValueError):
        bi.run_belief_state_investigation(available_probes=menu, probe_costs={"service_health": 0}, now=NOW)


def test_downstream_competing_graphs_and_snr_gated_multimodal_fusion() -> None:
    rng = np.random.default_rng(1630)
    fit = rng.normal(size=(280, 4))
    fit[:, 1] += 0.72 * fit[:, 0]
    cal = np.stack([rng.normal(size=(24, 4)) for _ in range(39)])
    for k in range(39):
        cal[k, :, 1] += 0.72 * cal[k, :, 0]
    obs = rng.normal(size=(24, 4))
    obs[:, 0] += 3.5
    obs[:, 1] += 0.72 * obs[:, 0]
    scm_ext = fit_scm_models(fit, [(0, 1)], extended_bases=True)
    res = localize_scm(
        fit, cal, obs, [(0, 1)], fitted=scm_ext,
        mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True,
        partial_identification=True, discover_topology=True, extended_bases=True,
        empirical_restoration_gates=True,
    )
    assert res.topology_uncertainty is not None
    assert "graph_invariant_localized" in res.topology_uncertainty
    assert "competing_localized_sets" in res.topology_uncertainty

    # SNR-gated fusion suppresses log noise when metric margin is decisive & activates when ambiguous!
    ord_clear, _, meta_clear = fuse_multimodal_evidence(
        ["a", "b"], metric_scores={"a": 200.0, "b": 1.0}, log_err_z={"b": 1.5}, log_metric_gap_gate=1.5,
    )
    assert ord_clear[0] == "a"
    assert math.isclose(meta_clear["log_coverage"], 0.0, abs_tol=1e-9)

    ord_amb, _, meta_amb = fuse_multimodal_evidence(
        ["a", "b"], metric_scores={"a": 3.0, "b": 2.9}, log_err_z={"b": 8.0}, log_metric_gap_gate=1.5, w_err=0.65,
    )
    assert ord_amb[0] == "b"
    assert meta_amb["log_coverage"] > 0.4
