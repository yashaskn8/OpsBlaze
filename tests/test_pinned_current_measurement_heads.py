"""Known historical local measurements do not prove a currently observed fault."""
from datetime import UTC, datetime, timedelta
import queue
import time

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def measured_queue(capacity, *, fail):
    """Use real bounded operations, not synthetic terminal outcome flags."""
    q = queue.Queue(maxsize=capacity)
    if fail:
        for value in range(capacity):
            q.put_nowait(value)
    started = time.perf_counter_ns()
    failed = 0
    try:
        q.put("sample", timeout=.001)
    except queue.Full:
        failed = 1
    elapsed = (time.perf_counter_ns() - started) / 1_000_000
    assert failed == int(fail)
    return {
        "queue_capacity": capacity, "queue_depth": q.qsize(), "enqueue_attempt_count": 1,
        "blocked_enqueue_count": failed, "failed_enqueue_count": failed,
        "queue_wait_ms": elapsed, "saturated": q.full(),
    }


def receipt(svc, payload, *, source="local-collector", revision="r1", observed=0,
            ingested=0, availability="OBSERVED", freshness=300, kind="resource_queue_metrics"):
    return build_evidence_record(
        source_kind=kind, target_service=svc, source_id=source, target_version=revision,
        payload=payload, availability=availability, freshness_window_seconds=freshness,
        observed_at=NOW - timedelta(seconds=observed), ingested_at=NOW - timedelta(seconds=ingested),
    )


@pytest.mark.parametrize("head", ["MISSING", "UNAVAILABLE", "stale_cached", "invalid", "profile_changed",
                                  "unscoped_saturation", "same_time_opposite", "future_ingestion"])
def test_previous_measured_queue_failure_is_not_current_after_ambiguous_head(head):
    old = receipt("a", measured_queue(3, fail=True), observed=20, ingested=15)
    if head in {"MISSING", "UNAVAILABLE"}:
        latest = receipt("a", {}, availability=head)
    elif head == "stale_cached":
        # The newest collection delivered a much older cached observation.
        latest = receipt("a", measured_queue(3, fail=True), observed=360, freshness=300)
    elif head == "invalid":
        payload = measured_queue(3, fail=True)
        payload["failed_enqueue_count"] = 2  # Contradicts the measured one attempt.
        latest = receipt("a", payload)
    elif head == "profile_changed":
        latest = receipt("a", measured_queue(4, fail=False), revision="r2")
    elif head == "unscoped_saturation":
        # Actual successful admission leaves the measured queue full.
        latest = receipt("a", measured_queue(1, fail=False))
    elif head == "same_time_opposite":
        latest = receipt("a", measured_queue(3, fail=False), observed=20, ingested=15)
    else:
        latest = receipt("a", measured_queue(3, fail=False), ingested=-1)
    independent = receipt("b", measured_queue(5, fail=True))
    green = receipt("a", {"healthy": True, "status_code": 200}, kind="service_health")
    rows = [old, latest, independent, green]
    for data in (rows, list(reversed(rows))):
        report = analyze_operational_evidence(data, now=NOW)
        assert [r["service"] for r in report.root_causes] == ["b"]
        assert report.evidence_summary["root_set_complete"] is False
        assert report.evidence_summary["root_set_scope"] == "unresolved_current_direct_measurements"
        assert not report.recommendations
        unresolved, = report.evidence_summary["unresolved_direct_measurement_heads"]
        assert unresolved["service"] == "a"
        assert old.evidence_id in unresolved["historical_positive_evidence_ids"]
        assert latest.evidence_id in unresolved["current_head_evidence_ids"]
        assert old.evidence_id not in report.evidence_summary.get("superseded_direct_evidence_ids", ())


def test_unresolved_sole_prior_fault_cannot_be_laundered_through_health_failure_or_clear():
    old = receipt("a", measured_queue(3, fail=True), observed=20, ingested=15)
    latest = receipt("a", {}, availability="UNAVAILABLE")
    for code in (200, 503):
        health = receipt("a", {"healthy": code == 200, "status_code": code}, kind="service_health")
        report = analyze_operational_evidence([old, latest, health], now=NOW)
        assert report.decision == "ABSTAIN"
        assert not report.root_causes and not report.recommendations
        assert "CURRENT_DIRECT_MEASUREMENT_UNRESOLVED" in report.abstention_reasons


def test_independent_source_or_fresh_reacquisition_remains_actual_positive():
    old = receipt("a", measured_queue(3, fail=True), observed=20, ingested=15)
    own_failed_poll = receipt("a", {}, availability="UNAVAILABLE", observed=10, ingested=8)
    other_failed_poll = receipt("a", {}, availability="UNAVAILABLE", source="other")
    valid_latest = receipt("a", measured_queue(3, fail=True))
    for rows in ([old, other_failed_poll], [old, own_failed_poll, valid_latest]):
        report = analyze_operational_evidence(rows, now=NOW)
        assert [r["service"] for r in report.root_causes] == ["a"]
        assert not report.evidence_summary.get("unresolved_direct_measurement_heads")


def test_new_profile_current_positive_not_erased_but_cannot_authorize_previous_scope():
    old = receipt("a", measured_queue(3, fail=True), observed=20, ingested=15)
    current = receipt("a", measured_queue(7, fail=True), revision="r2")
    report = analyze_operational_evidence([old, current], now=NOW)
    [root] = report.root_causes
    assert root["service"] == "a"
    assert root["supporting_evidence_ids"] == [current.evidence_id]
    assert not report.recommendations and report.evidence_summary["root_set_complete"] is False
    head, = report.evidence_summary["unresolved_direct_measurement_heads"]
    assert old.evidence_id in head["historical_positive_evidence_ids"]
    assert head["reasons"] == ["MEASUREMENT_PROFILE_CHANGED"]


def test_unscoped_legacy_failure_path_stays_unchanged():
    legacy = receipt("a", {"saturated": True, "queue_depth": 50, "queue_wait_ms": 100},
                     observed=20, ingested=15)
    latest = receipt("a", {}, availability="UNAVAILABLE")
    report = analyze_operational_evidence([legacy, latest], now=NOW)
    assert [r["service"] for r in report.root_causes] == ["a"]
    assert not report.evidence_summary.get("unresolved_direct_measurement_heads")


def test_generic_config_hint_cannot_replace_withheld_registered_revision_measurement():
    old = receipt("a", {
        "config_measurement_available": True,
        "configuration_measurement_scope": "registered_loaded_revision",
        "expected_loaded_revision": "build-2",
        "observed_loaded_revision": "build-1",
        "config_mismatch": True,
    }, source="ops.config", kind="deployment_config_change", observed=20, ingested=15)
    latest = receipt("a", {}, source="ops.config", kind="deployment_config_change", availability="UNAVAILABLE")
    hint = receipt("a", {"healthy": False, "status_code": 503, "body_fields": {"error": "config mismatch"}},
                   kind="service_health")
    report = analyze_operational_evidence([old, latest, hint], now=NOW)
    assert report.decision == "ABSTAIN"
    assert not report.root_causes and not report.recommendations
    assert "CURRENT_DIRECT_MEASUREMENT_UNRESOLVED" in report.abstention_reasons
    q = receipt("a", measured_queue(3, fail=True), kind="resource_queue_metrics")
    report = analyze_operational_evidence([old, latest, hint, q], now=NOW)
    assert [r["fault_class"] for r in report.root_causes] == ["resource_pressure"]
    assert not report.recommendations


def test_tied_delivery_of_unavailable_cached_poll_does_not_establish_current_clear():
    older = receipt("a", measured_queue(3, fail=True), observed=20, ingested=10)
    measured_clear = receipt("a", measured_queue(3, fail=False))
    cached_poll = receipt("a", {}, observed=40, availability="UNAVAILABLE")
    report = analyze_operational_evidence([older, measured_clear, cached_poll], now=NOW)
    assert report.decision == "ABSTAIN" and not report.recommendations
    assert report.evidence_summary["unresolved_direct_measurement_heads"]
    assert not report.evidence_summary.get("unresolved_direct_measurement_transitions")
