import pytest

from backend.evidence_consistency import validate_service_counts


def snapshot():
    return {"alerts": [{"state": "firing", "labels": {"service": "checkout"}},
                       {"state": "pending", "labels": {"service": "checkout"}},
                       {"state": "pending", "labels": {}},
                       {"state": "firing", "labels": {"service": "other"}}],
            "service_evidence": {"unmatched_alerts": 2, "services": {
                "checkout": {"firing": 1, "pending": 1},
                "search": {"firing": 0, "pending": 0}}}}


def validate(report):
    validate_service_counts(report, report["service_evidence"]["services"])


def test_counts_match_alerts_including_unconfigured_services():
    validate(snapshot())


@pytest.mark.parametrize("name,state,value", [
    ("checkout", "firing", 0), ("checkout", "pending", 2),
    ("search", "firing", 1), ("search", "pending", False),
    ("checkout", "firing", 1.0), ("checkout", "pending", None),
])
def test_reject_group_count_disagreement(name, state, value):
    report = snapshot()
    report["service_evidence"]["services"][name][state] = value
    with pytest.raises(ValueError, match="counts disagree"):
        validate(report)


@pytest.mark.parametrize("value", [0, 3, True, None, 2.0])
def test_reject_unmatched_count_disagreement(value):
    report = snapshot()
    report["service_evidence"]["unmatched_alerts"] = value
    with pytest.raises(ValueError, match="unmatched count"):
        validate(report)


def test_missing_unmatched_count_rejected():
    report = snapshot()
    del report["service_evidence"]["unmatched_alerts"]
    with pytest.raises(ValueError, match="unmatched count"):
        validate(report)


@pytest.mark.parametrize("value", [[], {}, 1, True])
def test_malformed_service_label_rejected(value):
    report = snapshot()
    report["alerts"][0]["labels"]["service"] = value
    with pytest.raises(ValueError, match="service label"):
        validate(report)


def test_empty_alert_list_requires_zero_counts():
    report = snapshot()
    report["alerts"] = []
    report["service_evidence"] = {"unmatched_alerts": 0, "services": {
        "checkout": {"firing": 0, "pending": 0}}}
    validate(report)
