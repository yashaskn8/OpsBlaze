"""Request-bound observation controls; unrelated legacy RCA remains unchanged."""
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from random import Random

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 5, 2, tzinfo=UTC)


def span(s, ident, parent=None, *, children=(), failed=(), outcome="success", start=0, end=100_000_000, budget=None, violations=0):
    return {"trace_id": "t", "span_id": ident, "parent_span_id": parent, "service": s,
            "started_ns": start, "ended_ns": end, "status_code": 200 if outcome == "success" else 503,
            "outcome": outcome, "child_span_ids": list(children), "failed_dependency_span_ids": list(failed),
            "contract_violations": violations, "budget_ms": budget}


def receipt(spans, *, evidence_id="trace-evidence", source_kind="distributed_traces"):
    return build_evidence_record(source_kind=source_kind, target_service="gateway", source_id="instrumentation",
                                 evidence_id=evidence_id, observed_at=NOW, ingested_at=NOW, payload={"spans": spans})


def findings(*rows):
    report = analyze_operational_evidence(rows, now=NOW)
    result = report.evidence_summary["request_origin_findings"]
    assert result["causal_certificate"] is None
    assert not report.recommendations and not result["auto_execute"]
    return result


def test_propagation_root_is_observed_exception_not_gateway_and_retries_are_distinct():
    spans = [
        span("gateway", "r", children=["a", "b"]),
        span("service", "a", "r", outcome="local_exception", start=2, end=10_000_000),
        span("service", "b", "r", start=10_000_000, end=20_000_000),
    ]
    result = findings(receipt(spans))
    assert result["origin_services"] == ["service"]
    assert result["status"] == "COMPLETE_CAPTURE"
    assert not result["dependency_rejections"]
    spans[0].update(outcome="dependency_rejection", status_code=503, failed_dependency_span_ids=["a"])
    result = findings(receipt(spans))
    assert result["origin_services"] == ["service"]
    assert result["dependency_rejections"][0]["failed_child_service"] == "service"
    assert result["dependency_rejections"][0]["service"] == "gateway"


def test_parallel_child_union_and_local_contract_can_resolve_multiple_origins():
    spans = [
        span("gateway", "r", children=["a", "b"], budget=10),
        span("db", "a", "r", start=5_000_000, end=85_000_000, violations=1),
        span("cache", "b", "r", start=10_000_000, end=90_000_000),
    ]
    result = findings(receipt(spans))
    assert result["origin_services"] == ["db", "gateway"]
    gateway, = [e for e in result["local_events"] if e["service"] == "gateway"]
    assert gateway["local_elapsed_ns"] == 15_000_000
    assert gateway["mechanism"] == "local_elapsed_budget_exceeded"


def test_missing_observation_keeps_direct_local_signal_but_never_counts_missing_wait_as_local():
    spans = [
        span("gateway", "r", children=["a", "b"], budget=1),
        span("db", "a", "r", violations=1, start=3, end=4),
    ]
    result = findings(receipt(spans))
    assert result["status"] == "INCOMPLETE_CAPTURE"
    assert result["completed_requests"] == 0
    assert result["origin_services"] == ["db"]
    assert result["unresolved_requests"][0]["reasons"] == ["MISSING_CHILD"]


@pytest.mark.parametrize("change", ["cycle", "unlisted", "badtime", "rejected_success", "dupe", "invalid_status", "badbudget"])
def test_inconsistent_capture_is_not_origin_evidence(change):
    rows = [span("gateway", "r", children=["a"]), span("db", "a", "r", violations=1)]
    if change == "cycle":
        rows[0]["child_span_ids"].append("b")
        rows.extend([span("x", "b", "c", children=["c"]), span("y", "c", "b", children=["b"])])
    elif change == "unlisted":
        rows[0]["child_span_ids"] = []
    elif change == "badtime":
        rows[1]["ended_ns"] = 100_000_001
    elif change == "rejected_success":
        rows[0].update(outcome="dependency_rejection", status_code=503, failed_dependency_span_ids=["a"])
    elif change == "dupe":
        rows.append(rows[1].copy())
    elif change == "invalid_status":
        rows[1]["status_code"] = True
    else:
        rows[1]["budget_ms"] = "0.3"
    result = findings(receipt(rows))
    assert result["status"] == "INCOMPLETE_CAPTURE" and not result["local_events"]


def test_same_request_conflicting_receipts_and_stale_inputs():
    original = [span("gateway", "r", violations=1)]
    first = receipt(original)
    conflict = receipt([span("gateway", "r", violations=0)], evidence_id="different")
    result = findings(first, conflict)
    assert not result["local_events"]
    assert result["status"] == "INCOMPLETE_CAPTURE"
    assert findings(replace(first, observed_at=NOW - timedelta(hours=2)))["status"] == "INCOMPLETE_CAPTURE"
    assert findings(replace(first, sha256="0"*64))["status"] == "INCOMPLETE_CAPTURE"


def test_unexplained_operation_and_permutation_invariance():
    spans = [span("gateway", "r", children=["a", "b"], budget=1),
             span("x", "a", "r", outcome="other_failure", start=1, end=2),
             span("y", "b", "r", budget=1, start=3, end=10_000_000)]
    a = findings(receipt(spans))
    Random(3).shuffle(spans)
    b = findings(receipt(spans))
    assert a == b and a["status"] == "INCOMPLETE_CAPTURE"
    assert a["origin_services"] == ["gateway", "y"]


def test_structured_trace_cannot_change_legacy_operational_decision():
    health = build_evidence_record(source_kind="service_health", target_service="other", source_id="health",
                                   observed_at=NOW, ingested_at=NOW, payload={"healthy": True, "status_code": 200})
    legacy = asdict(analyze_operational_evidence([health], now=NOW))
    record = receipt([span("gateway", "r", outcome="local_exception")])
    candidate = asdict(analyze_operational_evidence([health, record], now=NOW))
    new = candidate["evidence_summary"].pop("request_origin_findings")
    assert new["origin_services"] == ["gateway"]
    assert new["causal_certificate"] is None
    assert candidate["evidence_summary"].pop("total_records") == legacy["evidence_summary"].pop("total_records") + 1
    # The additive ledger must disclose both admitted populations without
    # changing the legacy ordinary-path decision or any unrelated result.
    # Compare the complete new metadata contract before removing it from
    # the original full-report compatibility assertion.
    expected_legacy_ledger = {
        "scope": "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE",
        "counting_unit": "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS",
        "total_supplied_records": 1,
        "admitted_fresh_records": 1,
        "withheld_records": 0,
        "exclusive_admission_counts": {
            "ADMITTED_FRESH": 1, "STALE": 0, "MISSING": 0, "UNAVAILABLE": 0,
            "CORRUPTED": 0, "INVALID_ENVELOPE": 0, "CONFLICTING_IDENTITY": 0,
            "INVALID_IDENTITY": 0, "UNCLASSIFIED": 0,
        },
        "by_source_kind": {"service_health": {"ADMITTED_FRESH": 1}},
        "conflicting_rows_also_corrupted": 0,
        "ordinary_analysis_fresh_records": 1,
        "separately_routed_request_trace_records": 0,
        "admission_state": "ALL_SUPPLIED_ENVELOPES_ADMITTED",
        "required_telemetry_coverage": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "source_authenticity": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "causal_certification": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
    }
    expected_candidate_ledger = {
        **expected_legacy_ledger,
        "total_supplied_records": 2,
        "admitted_fresh_records": 2,
        "exclusive_admission_counts": {
            **expected_legacy_ledger["exclusive_admission_counts"],
            "ADMITTED_FRESH": 2,
        },
        "by_source_kind": {
            "distributed_traces": {"ADMITTED_FRESH": 1},
            "service_health": {"ADMITTED_FRESH": 1},
        },
        "separately_routed_request_trace_records": 1,
    }
    assert legacy["evidence_summary"].pop("evidence_admission_ledger") == expected_legacy_ledger
    assert candidate["evidence_summary"].pop("evidence_admission_ledger") == expected_candidate_ledger
    assert legacy == candidate
