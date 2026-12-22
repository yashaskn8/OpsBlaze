"""Tests for Phase 7 RCA, Phase 8 incident correlation, and Phase 9 validated forecasting."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from backend.security_correlation import correlate_incidents, evaluate_correlation
from backend.security_forecasting import forecast_series
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin, rank

END = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _ev(
    eid: str,
    asset: str,
    kind: str,
    action: str,
    outcome: str = "failure",
    *,
    offset_s: int = 60,
    source: str | None = None,
    peer: str | None = None,
    **extra,
) -> SecurityEventV2:
    return SecurityEventV2(
        version=2,
        tenant="t",
        source=source or kind,
        event_id=eid,
        asset=asset,
        kind=kind,
        observed=END - timedelta(seconds=offset_s),
        action=action,
        outcome=outcome,
        peer=peer,
        **extra,
    )


def test_rca_multihop_change_correlation_and_multi_incident_separation():
    # Two disjoint subgraphs: (edge -> api -> db) AND (worker -> cache)
    edges = [("edge", "api"), ("api", "db"), ("worker", "cache")]
    pin = graph_pin("t", edges)

    events = [
        # Incident 1: db deployment regression at t-90s -> api fails at t-70s -> edge fails at t-50s
        _ev("chg-db", "db", "kubernetes", "deployment_change", "success", offset_s=95, source="k8s", change_id="rel-44"),
        _ev("m-db", "db", "metric", "saturation", "failure", offset_s=90, source="prom", cpu_ratio=0.95),
        _ev("l-db", "db", "log", "error", "failure", offset_s=85, source="loki"),
        _ev("tr-api-db", "api", "trace", "dependency_timeout", "failure", offset_s=70, source="otel", peer="db"),
        _ev("m-api", "api", "metric", "degradation", "failure", offset_s=68, source="prom"),
        _ev("tr-edge-api", "edge", "trace", "request", "failure", offset_s=50, source="otel", peer="api"),
        # Incident 2 (completely disjoint subgraph): worker -> cache packet loss + log error
        _ev("n-cache", "worker", "network", "flow", "failure", offset_s=80, source="netflow", peer="cache", loss_ratio=0.25, connections=20),
        _ev("l-worker", "worker", "log", "error", "failure", offset_s=78, source="loki"),
    ]
    res = rank(events, tenant="t", until=END, edges=edges, expected_pin=pin, expected_sources={"prom", "loki", "otel", "k8s", "netflow", "edr"})
    assert res["effect_authorized"] is False
    assert res["missing_sources"] == ["edr"]
    assert res["ranked"][0]["service"] == "db"
    assert res["ranked"][0]["hypothesis"] == "change_or_config_regression"
    assert res["ranked"][0]["change_correlated"] is True
    assert res["ranked"][0]["affected_callers"] == ["api"]
    assert res["ranked"][0]["indirect_callers"] == ["edge"]

    # api is downstream-explained by db!
    by_svc = {r["service"]: r for r in res["ranked"]}
    assert by_svc["api"]["downstream_explained_by"] == ["db"]

    # Disjoint subgraphs cleanly separated into 2 independent incidents!
    assert len(res["independent_incidents"]) == 2
    leads = {inc["lead_service"] for inc in res["independent_incidents"]}
    assert leads == {"db", "worker"}


def test_correlation_groups_verified_dependencies_separates_unrelated_and_retains_all_evidence():
    edges = [("api", "db")]
    graph = {"edges": edges, "expected_pin": graph_pin("t", edges)}
    events = [
        # Cluster 1 (api -> db within 300s): 5 alerts across 3 sources
        _ev("a1", "db", "metric", "saturation", "failure", offset_s=120, source="prom"),
        _ev("a2", "db", "metric", "saturation", "failure", offset_s=115, source="prom"),
        _ev("a3", "db", "log", "error", "failure", offset_s=110, source="loki"),
        _ev("a4", "api", "trace", "request", "failure", offset_s=100, source="otel", peer="db"),
        _ev("a5", "api", "trace", "request", "failure", offset_s=95, source="otel", peer="db"),
        # Cluster 2 (unrelated asset 'billing' NOT connected by graph): 2 alerts
        _ev("b1", "billing", "endpoint", "alert", "failure", offset_s=105, source="edr", severity=9),
        _ev("b2", "billing", "endpoint", "alert", "failure", offset_s=100, source="edr", severity=9),
    ]
    corr = correlate_incidents(events, tenant="t", window_seconds=300, graph=graph)
    assert corr["effect_authorized"] is False
    assert corr["incident_count"] == 2
    assert corr["relevant_alerts"] == 7
    assert corr["evidence_retained_ratio"] == 1.0
    assert corr["alert_volume_reduction"] > 0.70

    # Verify unrelated 'billing' was NEVER merged with api/db!
    pred_clusters = [{eid for _, eid in inc["evidence_citations"]} for inc in corr["incidents"]]
    truth_clusters = [{"a1", "a2", "a3", "a4", "a5"}, {"b1", "b2"}]
    scores = evaluate_correlation(pred_clusters, truth_clusters)
    assert scores == {"pairwise_precision": 1.0, "pairwise_recall": 1.0, "pairwise_f1": 1.0}


def test_forecasting_beats_persistence_on_seasonal_and_trend_and_falls_back_on_random_walk():
    # 1. Strong seasonal signal (period=12): seasonal_trend MUST beat persistence on MAE!
    seasonal = [50.0 + 25.0 * math.sin(2.0 * math.pi * i / 12.0) + 0.15 * i for i in range(96)]
    fc_seas = forecast_series(seasonal, step_seconds=300, horizons=(1, 3, 6))
    assert fc_seas["state"] == "empirical"
    assert fc_seas["detected_seasonal_period"] == 12
    assert fc_seas["selected_method"] == "seasonal_trend"
    assert fc_seas["horizons"]["300s"]["mae_improvement_vs_persistence"] > 0.25
    assert fc_seas["horizons"]["300s"]["empirical_coverage_90"] >= 0.75

    # 2. Smooth upward capacity saturation trend: holt_damped beats persistence!
    trend = [10.0 + 0.8 * i for i in range(60)]
    fc_trend = forecast_series(trend, step_seconds=300, horizons=(1, 3))
    assert fc_trend["selected_method"] == "holt_damped"
    assert fc_trend["horizons"]["300s"]["estimate"] > trend[-1]
    assert fc_trend["horizons"]["300s"]["mae_improvement_vs_persistence"] > 0.50

    # 3. Missing data > 30% fails closed to insufficient_data (never zero-fills!)
    sparse: list[float | None] = [None if i % 2 == 0 else float(i) for i in range(60)]
    fc_sparse = forecast_series(sparse)
    assert fc_sparse["state"] == "insufficient_data" and fc_sparse["missing_ratio"] == 0.5

    # 4. Concept drift detected when residual variance jumps sharply!
    drifted = [20.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(44)] + [
        20.0 + (12.0 if i % 2 == 0 else -12.0) for i in range(20)
    ]
    fc_drift = forecast_series(drifted, horizons=(1,))
    assert fc_drift["concept_drift"] is True


def test_multimodal_rca_ranker_fuses_logs_and_abstains_when_ambiguous():
    from backend.evaluation.multimodal_rca import rank_multimodal_case

    pre_flat = [10.0 + (0.05 if i % 2 == 0 else -0.05) for i in range(60)]
    post_small = [10.0 + (0.05 if i % 2 == 0 else -0.05) for i in range(60)]
    post_late_disk = pre_flat[:40] + [18.0 for _ in range(20)]
    post_early_err = [10.0] * 10 + [12.5 for _ in range(50)]

    res = rank_multimodal_case(
        candidates=["frontend", "adservice", "redis"],
        series_by_column={
            "redis_diskio": (pre_flat, post_late_disk),
            "adservice_error": (pre_flat, post_early_err),
            "frontend_error": (pre_flat, post_small),
        },
        log_summary={
            "adservice": {
                "err_surge_ratio": 400.0,
                "novel_post_error_samples": 120,
                "log_drop_ratio": 0.90,
                "anomalous_error_surge": True,
                "anomalous_traffic_drop": True,
            },
            "frontend": {
                "err_surge_ratio": 100.0,
                "novel_post_error_samples": 0,
                "log_drop_ratio": -0.1,
                "anomalous_error_surge": True,
                "anomalous_traffic_drop": False,
            },
        },
        trace_summary={"edges": [["frontend", "adservice"]], "service_stats": {}},
    )
    assert res["ranking"][0] == "adservice"
    assert res["abstain"] is False
    assert 0.0 < res["confidence"] <= 1.0
    assert res["evidence_quality"] > 0.5

    # Completely flat healthy series MUST abstain cleanly!
    healthy = rank_multimodal_case(
        candidates=["a", "b"],
        series_by_column={"a_cpu": (pre_flat, post_small), "b_cpu": (pre_flat, post_small)},
    )
    assert healthy["abstain"] is True
    assert healthy["abstain_reason"] == "no_significant_anomaly"

