"""Causal fan-out attribution requires observed, comparable callee evidence."""
from dataclasses import replace

import pytest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case

CANDIDATES = ["gateway", "catalog", "orders"]


def traced_callee(**changes):
    return {"pre_spans": 8, "post_spans": 8, "pre_self_p90_us": 2000.0,
            "post_self_p90_us": 2100.0, "local_leaf_post_errors": 0,
            "pre_known_statuses": 8, "post_known_statuses": 8, **changes}


def rank(*, config, callee_rows, status_coverage=1.0, edge_overrides=None):
    return rank_causal_case(
        candidates=CANDIDATES, series_by_column={},
        log_v2={"gateway": {"novel_err_idf_score": 10.0, "novel_err_unique_count": 1,
                            "remote_client_err_delta": 5, "first_novel_err_onset_s": 2.0}},
        trace_v2={"status_code_coverage": status_coverage,
                  "edges_v2": [{"caller": "gateway", "callee": target,
                                "pre_calls": 8, "post_calls": 8, "lat_ratio": 3.0,
                                **(edge_overrides or {}).get(target, {})}
                               for target in CANDIDATES[1:]],
                  "service_stats": {"gateway": traced_callee(), **callee_rows}},
        config=config,
    )


def config(factory):
    return replace(factory(), enable_adaptive_fusion=False, enable_graph_independent=False,
                   require_observed_fanout_evidence=True)


@pytest.mark.parametrize("factory", [CausalEngineConfig.omega_x_v3, CausalEngineConfig.omega_xi_v4,
                                      CausalEngineConfig.omega_xii_v5, CausalEngineConfig.omega_xiii_v6])
@pytest.mark.parametrize("incomplete,coverage", [
    ({}, 1.0),
    ({"catalog": traced_callee()}, 1.0),
    ({"catalog": traced_callee(), "orders": traced_callee(pre_spans=0, pre_self_p90_us=0)}, 1.0),
    ({"catalog": traced_callee(), "orders": traced_callee(post_spans=0, post_self_p90_us=0)}, 1.0),
    ({"catalog": traced_callee(), "orders": {"pre_spans": 8, "post_spans": 8}}, 1.0),
    ({"catalog": traced_callee(), "orders": traced_callee(post_known_statuses=0)}, 0.0),
    ({"catalog": traced_callee(), "orders": traced_callee(post_known_statuses=7)}, 1.0),
])
def test_unobserved_callee_health_does_not_trigger_caller_network_bonus(factory, incomplete, coverage):
    cfg = config(factory)
    enabled = rank(config=cfg, callee_rows=incomplete, status_coverage=coverage)
    control = rank(config=replace(cfg, enable_edge_latency_attribution=False),
                   callee_rows=incomplete, status_coverage=coverage)
    # Qualified fan-out evidence alone may change an ordinal score; missing
    # evidence must not qualify. The same source and every other policy are held fixed.
    assert enabled == control
    legacy = rank(config=replace(cfg, require_observed_fanout_evidence=False),
                  callee_rows=incomplete, status_coverage=coverage)
    assert legacy != control  # Frozen comparator's historical limitation remains reproducible.


def test_observed_comparable_healthy_callees_can_still_support_fanout_hypothesis():
    cfg = config(CausalEngineConfig.omega_xiii_v6)
    rows = {name: traced_callee() for name in CANDIDATES[1:]}
    enabled = rank(config=cfg, callee_rows=rows)
    control = rank(config=replace(cfg, enable_edge_latency_attribution=False), callee_rows=rows)
    observed_scores = {h["service"]: h["score"] for h in enabled["hypotheses"]}
    comparison_scores = {h["service"]: h["score"] for h in control["hypotheses"]}
    assert observed_scores["gateway"] > comparison_scores["gateway"]
    assert enabled["ranking"][0] == "gateway"


def test_exact_known_status_counts_from_observed_spans_not_legacy_rounded_coverage():
    from backend.evaluation.enriched_rca_features import (
        extract_enriched_trace_features,
        extract_observed_trace_features,
    )
    rows = []
    for phase in (0, 1):
        for i in range(8):
            rows.append((f"{phase}-{i}", "span", None, "catalog", "op", float(phase * 20 + i),
                         2100.0, "UNSET" if phase == 1 and i == 0 else 200))
    observed = extract_observed_trace_features(rows, inject_time=20)
    legacy = extract_enriched_trace_features(rows, inject_time=20)
    st = observed["service_stats"]["catalog"]
    assert st["pre_known_statuses"] == st["pre_spans"] == st["post_spans"] == 8
    assert st["post_known_statuses"] == 7
    assert "post_known_statuses" not in legacy["service_stats"]["catalog"]


@pytest.mark.parametrize("edge", [{"pre_calls": 0}, {"post_calls": 4}, {"post_calls": True}])
def test_low_or_unmeasured_edge_phase_support_cannot_qualify_fanout(edge):
    cfg = config(CausalEngineConfig.omega_xi_v4)
    rows = {name: traced_callee() for name in CANDIDATES[1:]}
    options = {"callee_rows": rows, "edge_overrides": {"orders": edge}}
    assert rank(config=cfg, **options) == rank(config=replace(cfg, enable_edge_latency_attribution=False), **options)


def test_global_missing_status_does_not_erase_exact_callee_local_coverage():
    cfg = config(CausalEngineConfig.omega_xi_v4)
    rows = {name: traced_callee() for name in CANDIDATES[1:]}
    # Statuses on unrelated services can be unknown; exact local counts suffice.
    out = rank(config=cfg, callee_rows=rows, status_coverage=0.50)
    control = rank(config=replace(cfg, enable_edge_latency_attribution=False), callee_rows=rows, status_coverage=0.50)
    assert out["hypotheses"][0]["score"] > control["hypotheses"][0]["score"]
