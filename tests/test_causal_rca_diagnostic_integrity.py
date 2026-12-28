"""Reported causal evidence is per-hypothesis, not global or assumed."""
from dataclasses import replace

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case

FLAT = [10.0] * 30
SHIFT = [100.0] * 30


def by_service(result):
    return {h["service"]: h for h in result["hypotheses"]}


def test_metric_only_distinguishes_observation_from_anomaly_support():
    result = rank_causal_case(candidates=["shift", "quiet", "unobserved"], series_by_column={
        "shift_cpu": (FLAT, SHIFT), "quiet_cpu": (FLAT, FLAT),
    })
    h = by_service(result)
    assert result["fusion_mode"] == "metrics_only_incumbent"
    assert h["shift"]["modalities_available"] == ["metrics"]
    assert h["shift"]["supporting_observations"]
    assert h["quiet"]["modalities_available"] == ["metrics"]
    assert h["quiet"]["supporting_observations"] == []
    assert h["unobserved"]["modalities_available"] == []
    assert set(h["unobserved"]["missing_evidence"]) == {"metrics", "logs", "traces", "topology"}
    assert h["unobserved"]["temporal_consistency"] == "onset_unavailable"
    assert all(row["explanation_coverage_kind"] == "metric_leader_proxy_not_causal_coverage" for row in h.values())


def test_adaptive_metric_dominant_fallback_does_not_borrow_other_services_modalities():
    result = rank_causal_case(candidates=["shift", "log", "unobserved"],
        series_by_column={"shift_cpu": (FLAT, SHIFT)},
        log_v2={"log": {"pre_total": 10, "post_total": 10}}, config=CausalEngineConfig.omega_xi_v4())
    assert result["fusion_mode"] == "adaptive_metric_dominant_preserved"
    # Numerical algorithm untouched: these valid inputs previously produced
    # exactly this fallback score and confidence, including deterministic ties.
    assert result["ranking"] == ["shift", "log", "unobserved"]
    assert result["confidence"] == 0.9448
    assert result["abstain"] is False
    h = by_service(result)
    assert h["shift"]["score"] == 23.1704
    assert h["shift"]["modalities_available"] == ["metrics"]
    assert set(h["shift"]["missing_evidence"]) == {"logs", "traces"}
    assert h["log"]["modalities_available"] == ["logs"]
    assert set(h["log"]["missing_evidence"]) == {"metrics", "traces"}
    assert h["unobserved"]["modalities_available"] == []
    assert set(h["unobserved"]["missing_evidence"]) == {"metrics", "logs", "traces"}
    assert h["log"]["supporting_observations"] == h["unobserved"]["supporting_observations"] == []
    assert h["log"]["temporal_consistency"] == h["unobserved"]["temporal_consistency"] == "onset_unavailable"
    assert all("metric_dominant_ranking_not_multimodal_propagation" in row["confidence_limitations"] for row in h.values())


def test_legacy_rich_modalities_keep_unknown_onset_and_unscored_change_context():
    cfg = replace(CausalEngineConfig(), enable_v2_features=False, enable_adaptive_fusion=False)
    result = rank_causal_case(candidates=["logger", "traced", "change-only"], series_by_column={},
        log_summary={"logger": {"anomalous_error_surge": True, "err_surge_ratio": 8.0, "post_errors": 7}},
        trace_summary={"service_stats": {"traced": {"pre_spans": 10, "post_spans": 10, "post_errors": 7}}},
        change_services={"change-only"}, config=cfg)
    assert result["fusion_mode"] == "causal_multimodal_v1"
    h = by_service(result)
    assert h["logger"]["log_score"] > 0 and h["traced"]["trace_score"] > 0
    assert h["change-only"]["score"] == 0
    assert "recent_change_event" not in h["change-only"]["supporting_observations"]
    assert "unscored_change_context" in h["change-only"]["confidence_limitations"]
    assert all(row["earliest_onset_s"] is None and row["temporal_consistency"] == "onset_unavailable" for row in h.values())
    assert all(row["explanation_coverage_kind"] == "empty_topology_legacy_proxy_not_causal_coverage" for row in h.values())
    assert all(row["dependency_consistency"] == "no_verified_topology_edges" for row in h.values())
    assert all("no_observed_topology" in row["confidence_limitations"] for row in h.values())


def test_rich_trace_status_unknown_kept_separate_from_observed_span_latency():
    result = rank_causal_case(candidates=["traced", "missing"], series_by_column={}, trace_v2={
        "status_code_coverage": 0.0, "service_stats": {"traced": {
            "pre_spans": 15, "post_spans": 15, "pre_self_p90_us": 500.0, "post_self_p90_us": 20_000.0,
        }}}, config=replace(CausalEngineConfig(), enable_adaptive_fusion=False))
    h = by_service(result)
    assert h["traced"]["trace_score"] > 0
    assert h["traced"]["modalities_available"] == ["traces"]
    assert "trace_status_codes_null" in h["traced"]["missing_evidence"]
    assert "traces" in h["missing"]["missing_evidence"]
    assert h["traced"]["earliest_onset_s"] is None
    assert h["traced"]["temporal_consistency"] == "onset_unavailable"


def test_observed_dependency_proxy_never_claims_measured_propagation_coverage():
    result = rank_causal_case(candidates=["caller", "callee"], series_by_column={}, trace_v2={
        "status_code_coverage": 1.0, "edges": [["caller", "callee"]],
        "service_stats": {"callee": {"pre_spans": 10, "post_spans": 10, "local_leaf_post_errors": 8},
                          "caller": {"pre_spans": 10, "post_spans": 10}}},
        config=replace(CausalEngineConfig(), enable_adaptive_fusion=False))
    assert all(h["explanation_coverage_kind"] == "direct_topology_proxy_not_causal_coverage" for h in result["hypotheses"])


def test_exact_local_unknown_outcomes_not_hidden_by_global_coverage():
    result = rank_causal_case(candidates=["traced", "other"], series_by_column={}, trace_v2={
        "status_code_coverage": .90, "service_stats": {
            "traced": {"pre_spans": 10, "post_spans": 10, "pre_known_statuses": 0,
                       "post_known_statuses": 0, "pre_self_p90_us": 500.0, "post_self_p90_us": 20_000.0},
            "other": {"pre_spans": 100, "post_spans": 100, "pre_known_statuses": 100,
                      "post_known_statuses": 98}}},
        config=replace(CausalEngineConfig(), enable_adaptive_fusion=False))
    h = by_service(result)
    assert h["traced"]["trace_score"] > 0
    assert "trace_status_codes_null" in h["traced"]["missing_evidence"]
    assert "trace_status_codes_partial" in h["other"]["missing_evidence"]
