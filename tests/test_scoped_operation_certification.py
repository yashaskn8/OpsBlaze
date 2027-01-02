"""Scoped local diagnoses must never become legacy incident-root certificates."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from backend.investigator.adaptive_robust import _certify_root_causes
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    "scope",
    [
        {"incident_cause_certificate": False},
        {"scope": "observed_operation_given_realized_inputs"},
        {
            "scope": "observed_operation_given_realized_inputs",
            "incident_cause_certificate": False,
        },
    ],
)
def test_scoped_local_observation_cannot_become_incident_certificate(scope):
    receipt = build_evidence_record(
        source_kind="resource_queue_metrics",
        target_service="service",
        source_id="controlled-collector",
        evidence_id="measure",
        observed_at=NOW,
        ingested_at=NOW,
        payload={"saturated": True},
    )
    typed = {
        "service": "service",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": ["measure"],
    }
    local = {**typed, "fault_class": "application_failure", **scope}
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        abstention_reasons=(),
        hypotheses=(),
        root_causes=(typed, local),
    )
    cert, _, status = _certify_root_causes(report, [receipt], NOW)
    assert cert == (typed,)
    assert status == "PARTIALLY_CERTIFIED_DIRECT"
    report.root_causes = (local,)
    assert _certify_root_causes(report, [receipt], NOW)[0] == ()
    report.root_causes = (typed,)
    cert, _, status = _certify_root_causes(report, [receipt], NOW)
    assert cert == (typed,)
    assert status == "CERTIFIED_DIRECT"
