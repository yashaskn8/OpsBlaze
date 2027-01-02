"""A named historical loaded revision and expired direct polls are not current state."""
import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from tests.test_pinned_current_measurement_heads import NOW, measured_queue, receipt


def observe_loaded(path, expected):
    loaded = path.read_text()
    return {"expected_version": expected, "observed_version": loaded,
            "config_mismatch": expected != loaded, "change_detected": False}


@pytest.mark.parametrize("mode", ["missing", "unavailable", "invalid", "changed_revision", "both_stale"])
def test_actual_named_legacy_loaded_point_cannot_authorize_older_state(tmp_path, mode):
    path = tmp_path / "loaded-revision"
    path.write_text("build-1")
    old = receipt(
        "cfg", observe_loaded(path, "build-2"), kind="deployment_config_change",
        observed=900 if mode == "both_stale" else 20, ingested=899 if mode == "both_stale" else 15,
    )
    if mode in {"missing", "unavailable"}:
        path.unlink()
        with pytest.raises(FileNotFoundError):
            observe_loaded(path, "build-2")
        latest = receipt("cfg", {}, kind="deployment_config_change", availability=mode.upper())
    else:
        path.write_text("build-2")
        payload = observe_loaded(path, "build-2")
        if mode == "invalid":
            payload["config_mismatch"] = True
        latest = receipt(
            "cfg", payload, kind="deployment_config_change", observed=600 if mode == "both_stale" else 0,
            revision="r2" if mode == "changed_revision" else "r1",
        )
    independent = receipt("queue", measured_queue(3, fail=True))
    green = receipt("cfg", {"healthy": True, "status_code": 200}, kind="service_health")
    for rows in ([old, latest, green, independent], [independent, green, latest, old]):
        report = analyze_operational_evidence(rows, now=NOW, include_compositional_findings=True)
        assert [r["service"] for r in report.root_causes] == ["queue"]
        assert not report.recommendations and report.evidence_summary["root_set_complete"] is False
        head, = report.evidence_summary["unresolved_direct_measurement_heads"]
        assert old.evidence_id in head["historical_positive_evidence_ids"]
        assert latest.evidence_id in head["current_head_evidence_ids"]
        assert old.evidence_id not in report.evidence_summary.get("superseded_direct_evidence_ids", ())
        assert not any(r["service"] == "cfg" for r in
                       report.evidence_summary["compositional_findings"]["supported_local_findings"])


def test_legacy_actual_current_reacquisition_and_separate_source_are_preserved(tmp_path):
    path = tmp_path / "loaded-revision"
    path.write_text("build-1")
    old = receipt("cfg", observe_loaded(path, "build-2"), kind="deployment_config_change",
                  observed=20, ingested=15)
    failed_poll = receipt("cfg", {}, kind="deployment_config_change", availability="UNAVAILABLE",
                          observed=10, ingested=8)
    other = receipt("cfg", {}, kind="deployment_config_change", source="different-reader",
                    availability="UNAVAILABLE")
    path.write_text("build-3")
    current = receipt("cfg", observe_loaded(path, "build-2"), kind="deployment_config_change")
    for rows in ([old, other], [old, failed_poll, current]):
        report = analyze_operational_evidence(rows, now=NOW)
        assert [r["service"] for r in report.root_causes] == ["cfg"]
        assert not report.evidence_summary.get("unresolved_direct_measurement_heads")


def test_flag_only_legacy_measurement_retains_existing_route():
    old = receipt("cfg", {"config_mismatch": True, "change_detected": True},
                  kind="deployment_config_change", observed=20, ingested=15)
    latest = receipt("cfg", {}, kind="deployment_config_change", availability="UNAVAILABLE")
    report = analyze_operational_evidence([old, latest], now=NOW)
    assert [r["service"] for r in report.root_causes] == ["cfg"]
    assert not report.evidence_summary.get("unresolved_direct_measurement_heads")


@pytest.mark.parametrize("kind", ["resource_queue_metrics", "postgresql_observation"])
def test_expired_quantitative_point_history_does_not_disappear_as_current_clear(kind):
    if kind == "resource_queue_metrics":
        positive = measured_queue(3, fail=True)
        negative = measured_queue(3, fail=False)
    else:
        # Normalized explicit database-bound lock counters, distinct from
        # aggregate cluster pressure. Native SQLSTATE is independently
        # qualified using actual PostgreSQL operations in the native suite.
        clean = {
            "reachable": True, "contended": False, "lock_waiting_queries": 0,
            "ungranted_locks": 0, "max_lock_wait_seconds": 0.0, "connection_utilization": .25,
            "stats_scope": "database_bound_plus_cluster_capacity", "database_name": "ledger",
            "total_connections": 3, "active_connections": 1, "cluster_connections": 8,
            "max_connections": 12, "shared_ungranted_locks": 0,
            "cluster_connection_utilization": .6667,
        }
        negative = clean
        positive = {**clean,"contended": True,"lock_waiting_queries": 1,"ungranted_locks": 1,
                    "max_lock_wait_seconds": .002}
    old = receipt("expired", positive, kind=kind, observed=900, ingested=899)
    late_cached = receipt("expired", negative, kind=kind, observed=600)
    independent = receipt("active", measured_queue(3, fail=True))
    green = receipt("expired", {"healthy": True, "status_code": 200}, kind="service_health")
    report = analyze_operational_evidence([old, late_cached, green], now=NOW)
    assert report.decision == "ABSTAIN" and not report.root_causes
    assert "CURRENT_DIRECT_MEASUREMENT_UNRESOLVED" in report.abstention_reasons
    report = analyze_operational_evidence([old, late_cached, green, independent], now=NOW)
    assert [r["service"] for r in report.root_causes] == ["active"]
    assert not report.recommendations and report.evidence_summary["root_set_complete"] is False
    [head] = report.evidence_summary["unresolved_direct_measurement_heads"]
    assert head["historical_positive_evidence_ids"] == [old.evidence_id]
    assert head["withheld_evidence_ids"] == []
    # A separately stale primary source remains globally unresolved; the
    # scoped historical direct guard cannot launder unrelated stale data.
    unrelated = receipt("other", {"healthy": True,"status_code": 200}, kind="service_health", observed=900)
    report = analyze_operational_evidence([old, late_cached, green, independent, unrelated], now=NOW)
    assert report.decision == "ABSTAIN"
    assert "STALE_PRIMARY_TELEMETRY" in report.abstention_reasons
