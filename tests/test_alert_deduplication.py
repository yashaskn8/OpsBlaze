"""V1-02: snapshot-local deduplication at the trusted collector boundary."""
from copy import deepcopy

import pytest

from backend.prometheus_alerts import MAX_ALERTS, normalize


def alert():
    return {
        "state": "firing",
        "activeAt": "2026-11-30T04:30:00Z",
        "labels": {"alertname": "HighLatency", "service": "checkout", "instance": "private-a"},
        "annotations": {"description": "not part of identity"},
    }


def payload(*alerts):
    return {"status": "success", "data": {"alerts": list(alerts)}}


def test_exact_duplicate_is_counted_once_and_private_fields_are_not_projected():
    first = alert()
    duplicate = deepcopy(first)
    duplicate["labels"] = dict(reversed(list(first["labels"].items())))
    duplicate["activeAt"] = "2026-11-30T10:00:00+05:30"
    duplicate["annotations"] = {"description": "different"}
    assert normalize(payload(first, duplicate)) == [{
        "labels": {"alertname": "HighLatency", "service": "checkout"},
        "state": "firing",
        "active_at": "2026-11-30T04:30:00+00:00",
    }]


def test_same_public_projection_does_not_merge_distinct_instances():
    first = alert()
    second = deepcopy(first)
    second["labels"]["instance"] = "private-b"
    records = normalize(payload(first, second, deepcopy(first)))
    assert len(records) == 2
    assert records[0] == records[1]
    assert all("instance" not in item["labels"] for item in records)


@pytest.mark.parametrize("field,value", [
    ("state", "pending"),
    ("activeAt", "2026-11-30T04:31:00Z"),
])
def test_conflicting_duplicate_fails_entire_snapshot(field, value):
    first = alert()
    conflicting = deepcopy(first)
    conflicting[field] = value
    with pytest.raises(ValueError, match="conflicting active alert identity"):
        normalize(payload(first, conflicting))


@pytest.mark.parametrize("value", [None, 1, [], {"nested": "value"}])
def test_non_string_private_label_is_invalid_not_silently_ignored(value):
    first = alert()
    first["labels"]["instance"] = value
    with pytest.raises(ValueError, match="invalid full alert identity"):
        normalize(payload(first))


def test_invalid_duplicate_is_not_accepted_after_a_valid_record():
    first = alert()
    invalid = deepcopy(first)
    invalid["activeAt"] = "2026-11-30T04:30:00"
    with pytest.raises(ValueError, match="timezone"):
        normalize(payload(first, invalid))


def test_duplicate_state_is_not_carried_between_observations():
    first = alert()
    second = deepcopy(first)
    second["state"] = "pending"
    assert normalize(payload(first))[0]["state"] == "firing"
    assert normalize(payload(second))[0]["state"] == "pending"
    assert normalize(payload()) == []


def test_correlate_alerts_suppresses_storm_noise_while_preserving_critical_and_slo_burn():
    from backend.alert_triage import correlate_alerts

    alerts = []
    # 200 duplicate warning HighLatency alerts across checkout pods
    for i in range(200):
        alerts.append({
            "labels": {"alertname": "HighLatency", "service": "checkout", "severity": "warning"},
            "state": "firing",
            "active_at": "2026-11-30T04:20:00+00:00",
        })
    # 180 transient pending alerts younger than 60s
    for i in range(180):
        alerts.append({
            "labels": {"alertname": f"TransientSpike{i % 15}", "service": f"svc-{i % 10}", "severity": "warning"},
            "state": "pending",
            "active_at": "2026-11-30T04:29:40+00:00",
        })
    # 100 low-severity info noise alerts
    for i in range(100):
        alerts.append({
            "labels": {"alertname": f"PodRestartNotice{i % 8}", "service": "cache", "severity": "info"},
            "state": "firing",
            "active_at": "2026-11-30T04:10:00+00:00",
        })
    # 12 critical firing alerts (must NEVER be suppressed)
    for _ in range(12):
        alerts.append({
            "labels": {"alertname": "CheckoutDown", "service": "checkout", "severity": "critical"},
            "state": "firing",
            "active_at": "2026-11-30T04:28:00+00:00",
        })
    # 8 transient pending info alerts on a service experiencing SLO burn breach -> MUST escalate, never suppress
    for _ in range(8):
        alerts.append({
            "labels": {"alertname": "ErrorBudgetFastBurn", "service": "payments", "severity": "info"},
            "state": "pending",
            "active_at": "2026-11-30T04:29:50+00:00",
        })

    report = {
        "schema_version": 1,
        "source": "prometheus_active_alerts",
        "observed_at": "2026-11-30T04:30:00+00:00",
        "alerts": alerts,
        "service_evidence": {
            "version": 1,
            "services": {
                "payments": {
                    "firing": 0,
                    "pending": 8,
                    "signals": {"slo_burn": {"breached": True, "available": True}},
                },
            },
        },
    }
    correlated = correlate_alerts(report, min_pending_seconds=60)
    assert correlated["total_alerts"] == 500
    assert correlated["actionable_groups"] == 3
    assert correlated["grouped_duplicate_alerts"] == 199 + 11 + 7
    assert correlated["true_noise_suppressed_alerts"] == 180 + 100
    assert correlated["grouping_compression_ratio"] == pytest.approx((199 + 11 + 7) / 500)
    assert correlated["true_noise_suppression_ratio"] == pytest.approx(280 / 500)
    assert correlated["noise_reduction_ratio"] >= 0.95
    assert correlated["noise_suppression_ratio"] >= 0.80
    assert correlated["critical_total"] == 12
    assert correlated["critical_retained"] == 12
    assert correlated["critical_recall"] == 1.0
    assert correlated["slo_burn_escalations"] == 1
    assert correlated["groups"][0]["service"] == "payments"
    assert correlated["groups"][0]["slo_burn_breached"] is True
    assert correlated["groups"][1]["alertname"] == "CheckoutDown"
    assert correlated["groups"][2]["alertname"] == "HighLatency"


def test_correlate_alerts_handles_mixed_conflicting_and_missing_labels():
    from backend.alert_triage import correlate_alerts

    report = {
        "schema_version": 1,
        "source": "prometheus_active_alerts",
        "observed_at": "2026-11-30T04:30:00+00:00",
        "alerts": [
            # Simultaneous critical firing on service A + warning firing on service B
            {"labels": {"alertname": "HighLatency", "service": "svc-a", "severity": "critical"}, "state": "firing", "active_at": "2026-11-30T04:20:00+00:00"},
            {"labels": {"alertname": "HighLatency", "service": "svc-b", "severity": "warning"}, "state": "firing", "active_at": "2026-11-30T04:15:00+00:00"},
            # Conflicting firing + pending states for same service & alertname remain distinct groups
            {"labels": {"alertname": "QueueBacklog", "service": "svc-c", "severity": "warning"}, "state": "firing", "active_at": "2026-11-30T04:22:00+00:00"},
            {"labels": {"alertname": "QueueBacklog", "service": "svc-c", "severity": "warning"}, "state": "pending", "active_at": "2026-11-30T04:29:45+00:00"},
            # Delayed/missing service + missing active_at warning alert is retained (not blindly suppressed)
            {"labels": {"alertname": "UnlabeledDegradation", "severity": "warning"}, "state": "pending"},
            # Duplicate critical alerts compress into 1 actionable group while keeping 100% critical_recall
            {"labels": {"alertname": "HighLatency", "service": "svc-a", "severity": "critical"}, "state": "firing", "active_at": "2026-11-30T04:21:00+00:00"},
        ],
    }
    res = correlate_alerts(report, min_pending_seconds=60)
    assert res["critical_total"] == 2
    assert res["critical_retained"] == 2
    assert res["critical_recall"] == 1.0
    # 4 actionable groups: svc-a HighLatency(critical, count=2), svc-b HighLatency, svc-c QueueBacklog firing, UnlabeledDegradation pending
    assert res["actionable_groups"] == 4
    assert res["suppressed_groups"] == 1
    assert res["grouped_duplicate_alerts"] == 1
    assert res["true_noise_suppressed_alerts"] == 1


def test_correlate_alerts_rejects_invalid_inputs():
    from backend.alert_triage import correlate_alerts

    with pytest.raises(ValueError, match="unsupported observation schema"):
        correlate_alerts({"schema_version": 2})
    with pytest.raises(ValueError, match="non-negative"):
        correlate_alerts(
            {"schema_version": 1, "source": "prometheus_active_alerts", "alerts": []},
            min_pending_seconds=-1,
        )


def test_original_alert_limit_applies_before_deduplication():
    first = alert()
    assert len(normalize(payload(*([first] * MAX_ALERTS)))) == 1
    with pytest.raises(ValueError, match="oversized"):
        normalize(payload(*([first] * (MAX_ALERTS + 1))))
