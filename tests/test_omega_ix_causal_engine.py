"""Focused TDD regression tests for TITAN OMEGA IX large-mesh causal intelligence.

Covers:
1. OTel-aligned enriched log & trace feature extraction (Drain template masking,
   cross-service IDF, span self-time, leaf-error localization, weighted edges).
2. Starvation-drop IDF preventing downstream traffic-starved services from
   overriding the true upstream/auth root cause.
3. Cross-service template IDF isolating df=1 service-local exceptions from
   df>=4 mesh-wide propagated exceptions.
4. Common-callee triangulation from multiple callers emitting remote HTTP/RPC errors.
5. Tarjan SCC condensation preventing recursion errors or cycle amplification on
   cyclic microservice dependency graphs.
6. Graph-independent TORAI-style blind-spot localization when topology is absent.
7. Competing-hypothesis structured reasoning & runtime integration in security_rca.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from backend.evaluation.causal_rca_engine import (
    CausalEngineConfig,
    rank_causal_case,
    tarjan_scc,
)
from backend.evaluation.enriched_rca_features import (
    extract_enriched_log_features,
    extract_enriched_trace_features,
    normalize_log_template,
)
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin
from backend.security_rca import rank as runtime_rca_rank


def test_drain_template_normalizes_json_iso_timestamps_and_dynamic_ids() -> None:
    a = '{"t":{"$date":"2024-12-07T18:01:12.111+00:00"},"s":"I","c":"STORAGE","id":22430,"msg":"WiredTiger"}'
    b = '{"t":{"$date":"2024-12-07T19:45:59.999+00:00"},"s":"I","c":"STORAGE","id":99999,"msg":"WiredTiger"}'
    assert normalize_log_template(a) == normalize_log_template(b)

    c = "Receive ListRecommendations for product ids=['OLJCESPC7Z', '66VCHSJNUP']"
    d = "Receive ListRecommendations for product ids=['1YMWWN1N4O', 'L9ECAV7KIM']"
    assert normalize_log_template(c) == normalize_log_template(d)


def test_starvation_drop_idf_prevents_blaming_starved_downstream_services() -> None:
    """When an auth/gateway root causes 8 downstream services to lose 100% traffic,
    the starved services must NOT beat the root cause."""
    svcs = ["auth-svc"] + [f"downstream-{i}" for i in range(8)]
    series = {}
    log_v2 = {}
    for s in svcs:
        pre = [10.0 + (i % 3) * 0.1 for i in range(30)]
        if s == "auth-svc":
            post = [14.5 + (i % 3) * 0.1 for i in range(30)]
            log_v2[s] = {
                "pre_logs": 500, "post_logs": 520, "pre_errors": 5, "post_errors": 25,
                "err_surge_ratio": 5.0, "log_drop_ratio": -0.04, "anomalous_error_surge": True,
                "anomalous_traffic_drop": False, "pre_template_cardinality_ratio": 0.02,
                "novel_err_templates_count": 2, "novel_err_unique_count": 2, "novel_err_unique_events": 20,
                "novel_err_idf_score": 6.5, "err_template_surge_idf_score": 1.2,
                "novel_behav_unique_count": 1, "novel_behav_unique_events": 40, "novel_behav_idf_score": 3.7,
                "remote_client_err_delta": 0, "local_internal_err_delta": 15,
                "first_novel_err_onset_s": 1.0, "first_novel_behav_onset_s": 0.5,
            }
        else:
            post = [10.0 + (i % 3) * 0.1 for i in range(30)]
            log_v2[s] = {
                "pre_logs": 500, "post_logs": 0, "pre_errors": 0, "post_errors": 0,
                "err_surge_ratio": 0.0, "log_drop_ratio": 1.0, "anomalous_error_surge": False,
                "anomalous_traffic_drop": True, "pre_template_cardinality_ratio": 0.02,
                "novel_err_templates_count": 0, "novel_err_unique_count": 0, "novel_err_unique_events": 0,
                "novel_err_idf_score": 0.0, "err_template_surge_idf_score": 0.0,
                "novel_behav_unique_count": 0, "novel_behav_unique_events": 0, "novel_behav_idf_score": 0.0,
                "remote_client_err_delta": 0, "local_internal_err_delta": 0,
                "first_novel_err_onset_s": None, "first_novel_behav_onset_s": None,
            }
        series[f"{s}_cpu"] = (pre, post)

    res = rank_causal_case(
        candidates=svcs,
        series_by_column=series,
        log_v2=log_v2,
        trace_v2={"status_code_coverage": 0.0, "edges": [], "edges_v2": [], "service_stats": {}},
        config=CausalEngineConfig(),
    )
    assert res["ranking"][0] == "auth-svc"
    assert res["hypotheses"][0]["dependency_consistency"] in (
        "no_verified_topology_edges",
        "call_graph_blind_spot_isolated_node",
        "metric_dominant_incumbent_preserved",
    )


def test_cross_service_template_idf_separates_local_origin_from_propagated_exception() -> None:
    """Four downstream services emitting the identical TokenException (df=4) must lose to
    the single origin service emitting a unique df=1 failure template."""
    rows: list[tuple[float, str, str]] = []
    # Pre-onset healthy logs
    for t in range(100, 150):
        for s in ("auth-svc", "svc-a", "svc-b", "svc-c", "svc-d"):
            rows.append((float(t), s, "INFO request processed ok"))
    # Post-onset: 4 services emit identical propagated exception, auth-svc emits unique local error
    for t in range(200, 240):
        rows.append((float(t), "auth-svc", "ERROR NullPointerException null user token builder failed"))
        for s in ("svc-a", "svc-b", "svc-c", "svc-d"):
            rows.append((float(t + 1), s, "ERROR TokenException: Token is not properly constructed"))

    log_v2 = extract_enriched_log_features(rows, inject_time=200.0)
    assert log_v2["auth-svc"]["novel_err_unique_count"] == 1
    assert log_v2["svc-a"]["novel_err_unique_count"] == 0
    assert log_v2["auth-svc"]["novel_err_idf_score"] > 10.0 * log_v2["svc-a"]["novel_err_idf_score"]


def test_request_level_otel_self_time_and_leaf_error_localization() -> None:
    """A caller waiting on a slow/failing callee must NOT be blamed for the callee's self-time or leaf errors."""
    rows: list[tuple[str, str, str | None, str, str, float, float, int]] = []
    # Pre-onset healthy traces: frontend (5ms total, 1ms self) -> backend (4ms self)
    for i in range(30):
        tid = f"pre-{i}"
        t = 100.0 + i
        rows.append((tid, f"p-{i}", None, "frontend", "GET /checkout", t, 5000.0, 200))
        rows.append((tid, f"c-{i}", f"p-{i}", "backend", "POST /charge", t + 0.001, 4000.0, 200))
    # Post-onset: backend slows to 40ms self and returns 500; frontend waits 41ms (still 1ms self) and propagates 500
    for i in range(30):
        tid = f"post-{i}"
        t = 200.0 + i
        rows.append((tid, f"p2-{i}", None, "frontend", "GET /checkout", t, 41000.0, 500))
        rows.append((tid, f"c2-{i}", f"p2-{i}", "backend", "POST /charge", t + 0.001, 40000.0, 500))

    tr = extract_enriched_trace_features(rows, inject_time=200.0)
    assert tr["status_code_coverage"] == 1.0
    st_fe = tr["service_stats"]["frontend"]
    st_be = tr["service_stats"]["backend"]
    assert st_be["local_leaf_post_errors"] == 30
    assert st_fe["local_leaf_post_errors"] == 0
    assert st_fe["propagated_post_errors"] == 30
    assert math.isclose(st_fe["post_self_med_us"], 1000.0, rel_tol=0.05)
    assert st_be["post_self_med_us"] >= 39000.0

    # Ranking must select backend #1 even with identical flat metrics
    flat = ([10.0] * 30, [10.0] * 30)
    res = rank_causal_case(
        candidates=["frontend", "backend"],
        series_by_column={"frontend_cpu": flat, "backend_cpu": flat},
        trace_v2=tr,
        config=CausalEngineConfig(),
    )
    assert res["ranking"][0] == "backend"


def test_common_callee_triangulation_lifts_callee_when_callers_emit_remote_http_errors() -> None:
    """Three callers emitting HttpServerErrorException: 503 corroborate their shared callee."""
    rows: list[tuple[float, str, str]] = []
    for t in range(100, 140):
        for s in ("caller-1", "caller-2", "caller-3", "route-svc"):
            rows.append((float(t), s, "INFO ok"))
    for t in range(200, 225):
        for c in ("caller-1", "caller-2", "caller-3"):
            rows.append((float(t), c, "org.springframework.web.client.HttpServerErrorException: 503 Service Unavailable"))
        rows.append((float(t), "route-svc", "INFO RouteServiceImpl Modify success"))

    log_v2 = extract_enriched_log_features(rows, inject_time=200.0)
    edges = [["caller-1", "route-svc"], ["caller-2", "route-svc"], ["caller-3", "route-svc"]]
    edges_v2 = [
        {"caller": c, "callee": "route-svc", "pre_calls": 100, "post_calls": 95, "pre_err_calls": 0, "post_err_calls": 0, "call_drop_ratio": 0.05, "lat_ratio": 1.0}
        for c in ("caller-1", "caller-2", "caller-3")
    ]
    flat = ([10.0] * 30, [10.0] * 30)
    res = rank_causal_case(
        candidates=["caller-1", "caller-2", "caller-3", "route-svc"],
        series_by_column={f"{s}_cpu": flat for s in ("caller-1", "caller-2", "caller-3", "route-svc")},
        log_v2=log_v2,
        trace_v2={"status_code_coverage": 0.0, "edges": edges, "edges_v2": edges_v2, "service_stats": {}},
        config=CausalEngineConfig(),
    )
    assert res["ranking"][0] == "route-svc"
    assert "corroborated_by_callers" in res["hypotheses"][0]["dependency_consistency"]


def test_tarjan_scc_handles_deep_chain_and_cycles_without_recursion_error() -> None:
    nodes = [f"n{i}" for i in range(1200)]
    adj = {f"n{i}": {f"n{i + 1}"} for i in range(1199)}
    adj["n10"] = {"n11", "n8"}  # cycle 8 -> 9 -> 10 -> 8
    adj["n1199"] = set()
    sccs = tarjan_scc(nodes, adj)
    cycle_sccs = [c for c in sccs if len(c) > 1]
    assert cycle_sccs == [["n10", "n8", "n9"]]


def test_runtime_security_rca_emits_competing_hypotheses_and_preserves_contracts() -> None:
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
    edges = [["api", "db"], ["db", "cache"], ["cache", "db"]]  # includes mutual cycle db <-> cache
    pin = graph_pin("tenant-a", edges)
    events = [
        SecurityEventV2(
            version=2, tenant="tenant-a", source="prom", event_id="m-db",
            observed=now - timedelta(seconds=30), asset="db",
            kind="metric", outcome="failure", action="saturation", latency_ms=900.0,
        ),
        SecurityEventV2(
            version=2, tenant="tenant-a", source="prom", event_id="m-api",
            observed=now - timedelta(seconds=20), asset="api",
            kind="metric", outcome="failure", action="degradation", latency_ms=950.0,
        ),
        SecurityEventV2(
            version=2, tenant="tenant-a", source="otel", event_id="t-1",
            observed=now - timedelta(seconds=18), asset="api", peer="db",
            kind="trace", outcome="failure", action="request", latency_ms=920.0,
        ),
    ]
    out = runtime_rca_rank(events, tenant="tenant-a", until=now, edges=edges, expected_pin=pin)
    assert out["effect_authorized"] is False
    assert out["ranked"][0]["service"] == "db"
    assert "supporting_observations" in out["ranked"][0]
    assert "contradicting_observations" in out["ranked"][0]
    assert "dependency_consistency" in out["ranked"][0]
    assert "confidence_limitations" in out["ranked"][0]
