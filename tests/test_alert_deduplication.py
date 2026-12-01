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


def test_original_alert_limit_applies_before_deduplication():
    first = alert()
    assert len(normalize(payload(*([first] * MAX_ALERTS)))) == 1
    with pytest.raises(ValueError, match="oversized"):
        normalize(payload(*([first] * (MAX_ALERTS + 1))))
