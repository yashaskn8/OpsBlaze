"""Order, scope and missingness checks for OpenSearch response aggregation."""

from itertools import permutations

import httpx
import pytest

from backend import live_collector
from backend.opensearch_stats import summarize
from scripts.genesis3_nodes_grade import cases


def node(heap=21, available=90, docs=7):
    return {
        "jvm": {"mem": {"heap_used_percent": heap}},
        "fs": {"total": {"total_in_bytes": 100, "available_in_bytes": available}},
        "indices": {"docs": {"count": docs}},
    }


def test_two_independent_maxima_have_no_first_node_bias():
    peers = {"a": node(heap=97), "b": node(available=2), "c": node()}
    body = {"nodes": peers, "_nodes": {"total": 3, "successful": 3, "failed": 0}}
    report = summarize(body, {"number_of_nodes": 3})
    body["nodes"] = dict(reversed(peers.items()))
    assert report == summarize(body, {"number_of_nodes": 3})
    assert (report["jvm_heap_pct"], report["fs_used_ratio"], report["doc_count"]) == (
        97,
        0.98,
        21,
    )
    assert report["heap_complete"] and report["fs_complete"]


@pytest.mark.parametrize(
    "counts",
    [
        None,
        {},
        {"total": 2, "successful": 1, "failed": 1},
        {"total": 1, "successful": 1, "failed": False},
    ],
)
def test_untrusted_roster_retains_only_positive_evidence(counts):
    report = summarize({"nodes": {"a": node(heap=92)}, "_nodes": counts}, {})
    assert report["jvm_heap_pct"] == 92 and not report["heap_complete"]
    assert report["fs_used_ratio"] is None and report["doc_count"] is None


def test_legacy_single_node_and_inconsistent_roster():
    body = {"nodes": {"a": node()}}
    assert summarize(body, {})["doc_count"] == 7
    for health in ({"number_of_nodes": 2}, {"number_of_nodes": True}):
        assert summarize(body, health)["jvm_heap_pct"] is None
    assert summarize({"nodes": {"a": node(), "b": node()}}, {})["doc_count"] is None


def test_invalid_field_does_not_discard_independent_observations():
    peers = {"bad": node(heap=True, docs=False), "ok": node()}
    result = summarize({"nodes": peers}, {"number_of_nodes": 2})
    assert result["jvm_heap_pct"] is result["doc_count"] is None
    assert result["fs_complete"] and result["fs_used_ratio"] == 0.1
    peers["bad"] = {"jvm": ["wrong type"]}
    peers["ok"] = node(available=8)
    result = summarize({"nodes": peers}, {"number_of_nodes": 2})
    assert not result["fs_complete"] and result["fs_used_ratio"] == 0.92


def test_unnamed_peer_cannot_certify_health_or_contribute_a_hotspot():
    body = {"nodes": {"valid": node(), "  ": node(heap=99, available=1)}}
    result = summarize(body, {"number_of_nodes": 2})
    assert result["jvm_heap_pct"] is result["fs_saturated"] is None
    assert result["doc_count"] is None
    assert not result["heap_complete"] and not result["fs_complete"]


def test_no_rounding_a_clear_reading_into_overload_or_crossing_clusters():
    body = {"cluster_name": "x", "nodes": {"a": node()}}
    body["nodes"]["a"]["fs"]["total"] = {
        "total_in_bytes": 100000,
        "available_in_bytes": 8001,
    }
    assert not summarize(body, {})["fs_saturated"]
    for invalid in (None, {"nodes": []}, body):
        result = summarize(invalid, {"cluster_name": "y"})
        assert result["jvm_heap_pct"] is result["fs_used_ratio"] is None


@pytest.mark.asyncio
async def test_runtime_events_follow_masked_oracle_across_node_orders(monkeypatch):
    """Exercise the collector and event validation on a separate generated block."""

    def respond(request):
        assert request.method == "GET"
        if request.url.path == "/_cluster/health":
            return httpx.Response(200, json={"status": "green", **case.health})
        assert request.url.path == "/_nodes/stats/jvm,fs,indices"
        return httpx.Response(200, json={**case.body, "nodes": dict(order)})

    def offline_client(**kwargs):
        return httpx.AsyncClient(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(live_collector, "_collector_http_client", offline_client)
    for case in cases(981282, 1):
        for order in permutations(case.body["nodes"].items()):
            events, snapshot = await live_collector.collect_opensearch_observations(
                "http://127.0.0.1",
                tenant="fixture",
                source="os",
                state=live_collector.CollectorState(),
            )
            expected = [
                (asset, "saturation" if high else "recovery")
                for asset, high in zip(
                    ("opensearch-node", "opensearch-storage"),
                    case.expected[:2],
                    strict=True,
                )
                if high is not None
            ]
            assert [(e.asset, e.action) for e in events] == expected, case.kind
            assert snapshot["doc_count"] == case.expected[2]
