"""Request capture is bounded and does not manufacture legacy topology."""
from datetime import UTC, datetime

import pytest

from backend.probes.read_only_collectors import collect_request_trace_evidence


def span(**changes):
    return {
        "trace_id": "request-1", "span_id": "root-1", "parent_span_id": None,
        "service": "gateway", "started_ns": 1, "ended_ns": 1000,
        "status_code": 200, "outcome": "success", "failed_dependency_span_ids": [],
        "child_span_ids": [], "contract_violations": 0, **changes,
    }


def collect(spans):
    now = datetime.now(UTC)
    return collect_request_trace_evidence("gateway", spans, observed_at=now, ingested_at=now)


def test_trace_collector_preserves_only_observation_and_binds_digest():
    source = span()
    observed = collect([source])
    assert observed.verify_integrity()
    assert observed.payload == {"spans": [source]}
    assert observed.source_kind == "distributed_traces"
    assert observed.source_version == "request-trace-v1"
    source["child_span_ids"].append("another")
    assert observed.payload["spans"][0]["child_span_ids"] == []
    assert "edges" not in observed.payload and "edge_stats" not in observed.payload


@pytest.mark.parametrize("changes", [
    {"trace_id": None}, {"span_id": ""}, {"service": " gateway"},
    {"parent_span_id": 1}, {"started_ns": True}, {"ended_ns": -1},
    {"contract_violations": 0.5}, {"status_code": True},
    {"status_code": 600}, {"outcome": "guessed"},
    {"child_span_ids": "child"}, {"failed_dependency_span_ids": [None]},
    {"budget_ms": float("nan")}, {"budget_ms": float("inf")},
    {"budget_ms": True}, {"budget_ms": 0}, {"raw_exception": "private"},
])
def test_trace_collector_rejects_invalid_types_and_unknown_fields(changes):
    with pytest.raises(ValueError):
        collect([span(**changes)])


def test_trace_collector_never_truncates_a_large_request_into_complete_one():
    with pytest.raises(ValueError):
        collect([])
    with pytest.raises(ValueError):
        collect([span()] * 65)
    with pytest.raises(ValueError, match="MAX_PAYLOAD_BYTES"):
        collect([span(span_id="x" * 128, service="y" * 128)] * 40)
