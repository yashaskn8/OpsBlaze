"""TITAN OMEGA XIX: Tests for new multivariate, seasonal, VUS-PR, conformal, and hierarchical RCA integrations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from backend.entity_resolution import EntityNode, HierarchicalEntityGraph
from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.evaluation.normal_subspace import MultivariateQuadDetector
from backend.security_ingest import SecurityEvent
from backend.security_rca import graph_pin, rank
from backend.timeseries_intelligence import (
    causal_seasonal_robust_scores,
    compute_tsbad_range_vus_pr,
    seasonal_median_ewma_stream_scores,
)


def test_multivariate_quad_detector_causality_and_validation():
    rng = np.random.default_rng(42)
    fit_x = rng.normal(0.0, 1.0, size=(120, 6))
    fit_x[:, 1] = 0.8 * fit_x[:, 0] + rng.normal(0.0, 0.2, size=120)
    cal_x = rng.normal(0.0, 1.0, size=(60, 6))
    cal_x[:, 1] = 0.8 * cal_x[:, 0] + rng.normal(0.0, 0.2, size=60)
    det = MultivariateQuadDetector.fit(fit_x, cal_history=cal_x, n_regimes=3, drift_alpha=0.002)

    stream = rng.normal(0.0, 1.0, size=(100, 6))
    stream[:, 1] = 0.8 * stream[:, 0] + rng.normal(0.0, 0.2, size=100)
    stream[60:75, 0] += 6.0  # Breaks correlation between ch0 and ch1
    scores = det.score(stream)
    assert scores.shape == (100,)
    assert np.isfinite(scores).all()
    assert float(scores[65:75].mean()) > float(scores[10:50].mean()) + 2.0

    # Strict prefix causality: mutating future rows cannot affect past scores.
    mutated = stream.copy()
    mutated[50:] = 99.0
    np.testing.assert_allclose(det.score(mutated)[:50], scores[:50], rtol=1e-10, atol=1e-10)

    # Validation checks
    with pytest.raises(ValueError, match="hyperparameters"):
        MultivariateQuadDetector.fit(fit_x, drift_alpha=-0.1)
    with pytest.raises(ValueError, match="weights"):
        MultivariateQuadDetector.fit(fit_x, weights=(0.0, 0.0, 0.0, 0.0))
    with pytest.raises(ValueError, match="calibration width"):
        MultivariateQuadDetector.fit(fit_x, cal_history=cal_x[:, :4])
    with pytest.raises(ValueError, match="channel width"):
        det.score(stream[:, :4])


def test_seasonal_robust_and_despiked_stream_scores_causality_and_bounds():
    rng = np.random.default_rng(7)
    season = 12
    t = np.arange(120)
    base = 10.0 * np.sin(2.0 * np.pi * t / season) + rng.normal(0.0, 0.2, size=len(t))
    vals = base.tolist()
    vals[90] += 80.0  # Isolated single-tick spike
    vals[100:106] = [v + 60.0 for v in vals[100:106]]  # Sustained seasonal break

    raw = causal_seasonal_robust_scores(vals, season=season, k_days=5, fallback_win=12)
    sm = seasonal_median_ewma_stream_scores(vals, season=season, k_days=5, alpha=0.20, cap=12.0)
    assert raw.shape == sm.shape == (len(vals),)
    assert raw[90] > 5.0
    # Median-3 despike attenuates isolated single-point spike relative to sustained shift.
    assert sm[104] > sm[90]

    # Prefix causality
    perturbed = vals[:80] + [9999.0] * 40
    np.testing.assert_allclose(
        seasonal_median_ewma_stream_scores(perturbed, season=season)[:80],
        sm[:80],
        rtol=1e-10,
        atol=1e-10,
    )
    # Short series returns zeros safely; constant series stays zero.
    assert np.all(causal_seasonal_robust_scores([1.0] * 10, season=season) == 0.0)
    assert np.all(seasonal_median_ewma_stream_scores([5.0] * 60, season=season) == 0.0)

    with pytest.raises(ValueError, match="seasonal"):
        causal_seasonal_robust_scores(vals, season=1)
    with pytest.raises(ValueError, match="numeric"):
        causal_seasonal_robust_scores([float("nan")] * 10, season=season)
    with pytest.raises(ValueError, match="smoothing"):
        seasonal_median_ewma_stream_scores(vals, season=season, alpha=0.0)


def test_compute_tsbad_range_vus_pr_matches_known_properties():
    y = np.zeros(100, dtype=bool)
    y[40:55] = True
    exact = np.where(y, 8.0, 0.0)
    inverted = np.where(y, 0.0, 8.0)
    single = np.zeros(100, dtype=bool)
    single[50] = True
    s_single = np.zeros(100)
    s_single[50] = 10.0

    assert compute_tsbad_range_vus_pr(y, exact, sliding_window=20) == 1.0
    assert compute_tsbad_range_vus_pr(single, s_single, sliding_window=20) == 1.0
    assert compute_tsbad_range_vus_pr(y, inverted, sliding_window=20) < 0.25
    assert compute_tsbad_range_vus_pr(np.zeros(40, dtype=bool), np.zeros(40)) == 0.0
    # Repeated events where only 1 of 3 is detected must score below 0.5 due to multiplicative existence.
    y3 = np.zeros(150, dtype=bool)
    y3[20:30] = y3[70:80] = y3[120:130] = True
    s3 = np.zeros(150)
    s3[20:30] = 9.0
    assert compute_tsbad_range_vus_pr(y3, s3, sliding_window=20) < 0.50

    with pytest.raises(ValueError, match="aligned finite"):
        compute_tsbad_range_vus_pr(y, np.zeros(10))
    with pytest.raises(ValueError, match="window"):
        compute_tsbad_range_vus_pr(y, exact, sliding_window=-1)


def test_forecast_guarded_direct_symmetric_conformal_mode_and_validation():
    pattern = [10.0 + 3.0 * ((i % 24) in range(8, 16)) + 0.1 * (i % 5) for i in range(320)]
    res_sym = forecast_guarded_direct(
        pattern,
        horizons=(1, 3, 6),
        period=24,
        lower=0.0,
        interval_mode="symmetric_conformal",
    )
    res_asym = forecast_guarded_direct(pattern, horizons=(1, 3, 6), period=24, lower=0.0)
    for h in (1, 3, 6):
        assert res_sym[h]["estimate"] == pytest.approx(res_asym[h]["estimate"], abs=1e-11)
        assert res_sym[h]["method"] == res_asym[h]["method"]
        assert res_sym[h]["lower"] <= res_sym[h]["estimate"] <= res_sym[h]["upper"]
        # Unclipped symmetric mode centers estimate inside [lower, upper]
        assert res_sym[h]["lower"] > 0.0
        half_lo = res_sym[h]["estimate"] - res_sym[h]["lower"]
        half_hi = res_sym[h]["upper"] - res_sym[h]["estimate"]
        assert half_lo == pytest.approx(half_hi, abs=1e-9)

    with pytest.raises(ValueError, match="interval calibration mode"):
        forecast_guarded_direct(pattern, interval_mode="unknown")
    with pytest.raises(ValueError, match="interval calibration window"):
        forecast_guarded_direct(pattern, interval_window=2)
    with pytest.raises(ValueError, match="learning rate"):
        forecast_guarded_direct(pattern, interval_lr=0.9)
    with pytest.raises(ValueError, match="inflation"):
        forecast_guarded_direct(pattern, interval_inflate=5.0)


def test_security_rca_rank_integrates_hierarchical_entity_graph_safely():
    until = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    t0 = until - timedelta(minutes=2)
    edges = [("svc-api", "ctr-a"), ("svc-pay", "ctr-b")]
    pin = graph_pin("t1", edges)
    events = [
        SecurityEvent(
            version=1, tenant="t1", source="prom", event_id="m1", asset="ctr-a",
            kind="metric", observed=t0, action="degradation", outcome="failure",
        ),
        SecurityEvent(
            version=1, tenant="t1", source="prom", event_id="m2", asset="ctr-b",
            kind="metric", observed=t0, action="degradation", outcome="failure",
        ),
        SecurityEvent(
            version=1, tenant="t1", source="prom", event_id="m3", asset="host-01",
            kind="metric", observed=t0 - timedelta(seconds=5), action="degradation", outcome="failure",
        ),
    ]
    base_res = rank(events, tenant="t1", until=until, edges=edges, expected_pin=pin)
    assert "shared_infrastructure_failures" not in base_res

    eg = HierarchicalEntityGraph()
    eg.register_entity(EntityNode("host-01", "host", tenant_id="t1", valid_from="2026-01-01T00:00:00Z"))
    eg.register_entity(EntityNode("ctr-a", "container", parent_ids=("host-01",), tenant_id="t1"))
    eg.register_entity(EntityNode("ctr-b", "container", parent_ids=("host-01",), tenant_id="t1"))
    eg.register_entity(EntityNode("host-other", "host", tenant_id="t2"))
    eg.register_entity(EntityNode("ctr-expired", "container", parent_ids=("host-01",), tenant_id="t1", valid_to="2025-01-01T00:00:00Z"))

    enriched = rank(events, tenant="t1", until=until, edges=edges, expected_pin=pin, entity_graph=eg)
    assert enriched["effect_authorized"] is False
    assert [r["service"] for r in enriched["ranked"]] == [r["service"] for r in base_res["ranked"]]
    assert len(enriched["shared_infrastructure_failures"]) == 1
    assert enriched["shared_infrastructure_failures"][0]["host_id"] == "host-01"
    by_svc = {r["service"]: r for r in enriched["ranked"]}
    assert by_svc["host-01"]["entity_attribution"] == "shared_infrastructure_failure"
    assert by_svc["ctr-a"]["entity_attribution"] == "co_located_on_shared_host_failure"
    assert by_svc["ctr-b"]["entity_parents"] == ["host-01"]
    assert by_svc["ctr-a"]["entity_match_relation"] == "exact"
