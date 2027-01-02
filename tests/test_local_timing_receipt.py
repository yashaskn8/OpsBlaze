"""Independent local receipt binding, replay, fidelity and fail-closed controls."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from backend.investigator.local_timing_receipt import (
    LocalTraceBinding, export_local_timing_observation,
)
from backend.probes.read_only_collectors import collect_request_trace_evidence
from test_request_origin_intelligence import span

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def captured_and_bound(*, incomplete=False, budget=10, observed=NOW, ingested=NOW):
    # Use the already published overlap fixture with explicit null budgets
    # omitted for the existing collector contract. The independent acquisition
    # pin commits the actual source payload, rather than a proposed timing event.
    shapes = [
        span("gateway", "r", children=["a", "b"], budget=budget),
        span("db", "a", "r", start=5_000_000, end=85_000_000, violations=1),
        span("cache", "b", "r", start=10_000_000, end=90_000_000),
    ]
    source_spans = [{k:v for k,v in shape.items() if v is not None or k == "parent_span_id"}
                    for shape in (shapes[:2] if incomplete else shapes)]
    payload = {"spans": source_spans}
    expected_sha = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    record = collect_request_trace_evidence("gateway", source_spans, source_id="local-request-capture",
                                           observed_at=observed, ingested_at=ingested)
    record = replace(record, evidence_id="local-trace-receipt")
    expected = LocalTraceBinding("local-trace-receipt", "local-request-capture", "request-trace-v1",
                                  "gateway", None, expected_sha, observed, ingested, 300, "local-fixture-clock")
    return record, expected


def test_full_original_capture_replayed_with_measured_overlap_and_no_causal_authority():
    record, expected = captured_and_bound()
    receipt = export_local_timing_observation(record, binding=expected, now=NOW)
    assert receipt["status"] == "COMPLETE_CAPTURE"
    assert receipt["observation"]["payload_sha256"] == expected.payload_sha256
    assert receipt["observation"]["payload"] == record.payload
    assert receipt["observation"]["source_id"] == expected.source_id
    assert receipt["source_authenticity"] == "NOT_ESTABLISHED_BY_EXPORT"
    assert receipt["clock_scope"] == "SUPPLIED_COMMON_MONOTONIC_COORDINATE_NOT_VERIFIED"
    event, = receipt["timing_events"]
    assert event["local_elapsed_ns"] == 15_000_000
    assert event["local_budget_ms"] == 10
    assert event["duration_scope"] == "elapsed_outside_observed_child_spans_not_cpu_or_unique_cause"
    assert event["supporting_evidence_ids"] == [expected.evidence_id]
    assert receipt["causal_certificate"] is None
    assert not receipt["auto_execute"] and not receipt["delivery_authorized"]
    receipt["observation"]["payload"]["spans"][0]["budget_ms"] = 9
    assert record.verify_integrity()  # output never aliases source payload


@pytest.mark.parametrize("field,value", [
    ("evidence_id", "other"), ("source_id", "other"), ("source_version", "other"),
    ("target_service", "db"), ("target_version", "other"), ("payload_sha256", "0"*64),
    ("observed_at", NOW-timedelta(seconds=1)), ("ingested_at", NOW+timedelta(seconds=1)),
    ("freshness_window_seconds", 60), ("common_clock_id", ""),
])
def test_binding_mismatch_or_missing_clock_has_no_output_event(field, value):
    record, expected = captured_and_bound()
    receipt = export_local_timing_observation(record, binding=replace(expected, **{field:value}), now=NOW)
    assert receipt["status"] == "ABSTAIN"
    assert not receipt["timing_events"]
    assert receipt["causal_certificate"] is None and not receipt["delivery_authorized"]
    assert "observation" not in receipt


def test_incomplete_child_roster_retains_original_alone_without_timing_claim():
    record, expected = captured_and_bound(incomplete=True)
    receipt = export_local_timing_observation(record,binding=expected,now=NOW)
    assert receipt["status"] == "INCOMPLETE_CAPTURE"
    assert receipt["observation"]["payload"] == record.payload
    assert receipt["unresolved_requests"][0]["reasons"] == ["MISSING_CHILD"]
    assert receipt["timing_events"] == []


@pytest.mark.parametrize("clock", ["stale", "future", "digest"])
def test_stale_future_or_corrupted_payload_never_exports_timing(clock):
    observed = NOW-timedelta(seconds=301) if clock == "stale" else NOW
    ingested = NOW+timedelta(seconds=1) if clock == "future" else observed
    record, expected = captured_and_bound(observed=observed,ingested=ingested)
    if clock == "digest":
        record.payload["spans"][0]["budget_ms"] = 1
    receipt = export_local_timing_observation(record,binding=expected,now=NOW)
    assert receipt["status"] == "ABSTAIN" and not receipt["timing_events"]
    assert "observation" not in receipt


def test_complete_capture_without_breach_does_not_certify_health():
    record, expected = captured_and_bound(budget=20)
    receipt = export_local_timing_observation(record,binding=expected,now=NOW)
    assert receipt["status"] == "COMPLETE_CAPTURE" and receipt["timing_events"] == []
    assert receipt["root_set_status"] == "NOT_ESTABLISHED"
