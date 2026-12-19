from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.runtime_causal import _report_to_workbench_hypotheses
from backend.workbench import _project_recommendations, project_hypotheses

NOW = datetime(2026, 12, 19, tzinfo=UTC)
SERVICES = ("billing", "catalog", "fulfillment", "gateway", "inventory", "ledger")


def observed_health(service, kind, observed_at=NOW):
    payload = {
        "healthy": {"status_code": 200, "healthy": True},
        "unknown": {"status_code": 200, "healthy": None, "health_state": "UNKNOWN"},
        "fault": {"status_code": 503, "healthy": False},
    }[kind]
    return build_evidence_record(
        source_kind="service_health", target_service=service,
        source_id=f"fixture:{service}:{kind}", observed_at=observed_at, payload=payload,
    )


@pytest.mark.parametrize("service", SERVICES)
def test_healthy_case_never_promotes_health_to_a_cause(service):
    rec = observed_health(service, "healthy")
    report = analyze_operational_evidence([rec], now=NOW)
    assert report.decision == "NO_FAULT_CONFIRMED"
    assert report.root_causes == report.recommendations == ()
    assert report.evidence_summary["fresh_valid"] == 1
    assert _report_to_workbench_hypotheses(
        report, target_id=service, allow_recommendations=False,
    ) == []


@pytest.mark.parametrize("service", SERVICES)
def test_healthy_neighbor_does_not_convert_unknown_service_to_all_clear(service):
    other = "reporting"
    report = analyze_operational_evidence([
        observed_health(other, "healthy"), observed_health(service, "unknown"),
    ], now=NOW)
    assert report.decision == "ABSTAIN"
    assert "AMBIGUOUS_PRIMARY_HEALTH" in report.abstention_reasons
    assert report.root_causes == report.recommendations == ()
    conflicting = analyze_operational_evidence([
        observed_health(other, "healthy"), observed_health(service, "unknown"),
        observed_health(service, "healthy"),
    ], now=NOW)
    assert conflicting.decision == "ABSTAIN"

    later = NOW + timedelta(seconds=1)
    resolved = analyze_operational_evidence([
        observed_health(other, "healthy"), observed_health(service, "unknown"),
        observed_health(service, "healthy", later),
    ], now=later)
    assert resolved.decision == "NO_FAULT_CONFIRMED"


@pytest.mark.parametrize("service", SERVICES)
def test_genuine_fault_is_still_localized_without_blaming_healthy_neighbor(service):
    failure = observed_health(service, "fault")
    report = analyze_operational_evidence([
        observed_health("reporting", "healthy"), failure,
    ], now=NOW)
    assert report.decision == "RECOMMEND_RECOVERY"
    assert report.root_causes[0]["service"] == service
    assert failure.evidence_id in report.root_causes[0]["supporting_evidence_ids"]
    assert not any(h.fault_class == "healthy_no_fault" for h in report.hypotheses)
    assert report.recommendations and not any(rec.auto_execute for rec in report.recommendations)


def test_read_view_does_not_repeat_historical_pseudo_cause():
    ref = UUID("2d1d4908-fe17-4eba-8098-d4d168584fc2")
    evidence_refs = {"supporting_evidence_ids": [str(ref)], "counter_evidence_ids": []}
    view, incomplete = project_hypotheses([
        {"cause": "healthy_no_fault", "service": "billing", "role": "ROOT_CAUSE",
         "status": "SUPPORTED", **evidence_refs},
        {"cause": "application_failure", "service": "ledger", "role": "ROOT_CAUSE",
         "status": "SUPPORTED", **evidence_refs},
    ], {ref})
    assert not incomplete
    assert [item["cause"] for item in view] == ["application_failure"]
    assert view[0]["supporting_evidence_ids"] == [str(ref)]
    assert _project_recommendations([{"recommendation": {
        "fault_class": "healthy_no_fault", "target_service": "billing",
        "action_objective": "Historical non-fault annotation",
        "supporting_evidence_ids": [str(ref)],
    }}], {ref}) == []
