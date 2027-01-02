"""Measured historical-to-current transitions retain separate current fault evidence."""
from datetime import UTC, datetime, timedelta
import queue
import time

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def receipt(kind, service, payload, *, age=0, source="local-instrument", revision="v1",
            ingestion=NOW, availability="OBSERVED"):
    return build_evidence_record(
        source_kind=kind, target_service=service, source_id=source, target_version=revision,
        observed_at=NOW - timedelta(seconds=age), ingested_at=ingestion,
        availability=availability, payload=payload,
    )


def queue_measurement(capacity, fail):
    """Capture real bounded enqueue outcomes. Never allocate unbounded resources."""
    q = queue.Queue(maxsize=capacity)
    if fail:
        for i in range(capacity):
            q.put_nowait(i)
    began = time.perf_counter_ns()
    failures = 0
    try:
        q.put("observed", timeout=.002)
    except queue.Full:
        failures = 1
    elapsed = (time.perf_counter_ns() - began) / 1_000_000
    assert failures == int(fail)
    return {
        "queue_capacity": capacity, "queue_depth": q.qsize(), "enqueue_attempt_count": 1,
        "blocked_enqueue_count": failures, "failed_enqueue_count": failures,
        "queue_wait_ms": elapsed, "saturated": q.full(),
    }


def green(service):
    return receipt("service_health", service, {"status_code": 200, "healthy": True})


def test_new_quantified_clear_is_historical_not_global_clear_and_current_roots_survive():
    old = receipt("resource_queue_metrics", "retiring", queue_measurement(3, True), age=20)
    clear = receipt("resource_queue_metrics", "retiring", queue_measurement(3, False))
    current = [receipt("resource_queue_metrics", service, queue_measurement(3, True))
               for service in ("active-a", "active-b")]
    rows = [old, clear, *current, green("retiring"), green("active-a"), green("active-b")]
    for inputs in (rows, list(reversed(rows))):
        out = analyze_operational_evidence(inputs, now=NOW)
        assert {r["service"] for r in out.root_causes} == {"active-a", "active-b"}
        assert out.multi_fault_detected and not out.recommendations
        assert out.evidence_summary["root_set_complete"] is False
        assert out.evidence_summary["root_set_scope"] == "observed_direct_transition_incomplete_cause"
        evidence, = out.evidence_summary["unresolved_direct_measurement_transitions"]
        assert evidence["previous_positive_evidence_ids"] == [old.evidence_id]
        assert evidence["current_clear_evidence_ids"] == [clear.evidence_id]
        assert old.evidence_id in out.evidence_summary["superseded_direct_evidence_ids"]


def test_new_clear_after_actual_failure_cannot_confirm_stable_health():
    old = receipt("resource_queue_metrics", "svc", queue_measurement(3, True), age=20)
    clear = receipt("resource_queue_metrics", "svc", queue_measurement(3, False))
    report = analyze_operational_evidence([old, clear, green("svc")], now=NOW)
    assert report.decision == "ABSTAIN"
    assert "DIRECT_MEASUREMENT_TRANSITION_UNRESOLVED" in report.abstention_reasons
    assert not report.root_causes and not report.recommendations


@pytest.mark.parametrize("change", [
    "different_scope", "different_source", "different_revision", "same_time",
    "future_ingestion", "malformed", "missing_latest",
])
def test_unquantified_or_changed_head_cannot_supersede_measured_historical_fault(change):
    old = receipt("resource_queue_metrics", "q", queue_measurement(3, True), age=0 if change == "same_time" else 20)
    good = queue_measurement(4 if change == "different_scope" else 3, False)
    if change == "malformed":
        good["queue_capacity"] = 0
    newer = receipt(
        "resource_queue_metrics", "q", good, age=2 if change == "missing_latest" else 0,
        source="another-source" if change == "different_source" else "local-instrument",
        revision="v2" if change == "different_revision" else "v1",
        ingestion=NOW + timedelta(seconds=1) if change == "future_ingestion" else NOW,
    )
    rows = [old, newer, green("q")]
    if change == "missing_latest":
        rows.append(receipt("resource_queue_metrics", "q", {}, availability="UNAVAILABLE"))
    out = analyze_operational_evidence(rows, now=NOW)
    assert not out.evidence_summary.get("unresolved_direct_measurement_transitions")
    assert old.evidence_id not in out.evidence_summary.get("superseded_direct_evidence_ids", ())
    assert out.decision != "NO_FAULT_CONFIRMED"


def test_configuration_transition_compares_same_desired_revision_not_just_change_flag():
    old = receipt("deployment_config_change", "cfg", {
        "config_mismatch": True, "expected_version": "A", "observed_version": "B",
    }, age=12)
    clear = receipt("deployment_config_change", "cfg", {
        "config_mismatch": False, "change_detected": False,
        "expected_version": "A", "observed_version": "A",
    })
    fault = receipt("resource_queue_metrics", "independent", queue_measurement(3, True))
    report = analyze_operational_evidence([old, clear, fault, green("cfg")], now=NOW)
    assert {r["service"] for r in report.root_causes} == {"independent"}
    assert report.evidence_summary["root_set_complete"] is False and not report.recommendations
    transition, = report.evidence_summary["unresolved_direct_measurement_transitions"]
    assert transition["service"] == "cfg" and transition["current_clear_evidence_ids"] == [clear.evidence_id]
