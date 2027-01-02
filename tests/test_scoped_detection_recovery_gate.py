"""Scoped functional localization cannot gain recovery authority by planning."""
from types import SimpleNamespace

import pytest

from backend.investigator.recovery_planner import build_recovery_plan


def report(*roots):
    return SimpleNamespace(
        decision="RECOMMEND_RECOVERY", abstention_reasons=(), root_causes=roots,
        dependency_edges=(),
    )


def root(service="target", **extra):
    return {
        "service": service, "fault_class": "application_failure",
        "supporting_evidence_ids": ["fresh-evidence"], **extra,
    }


@pytest.mark.parametrize("scope", [
    "observed_operation_given_realized_inputs", "unknown_scope", None,
])
@pytest.mark.parametrize("approved", [False, True])
def test_scoped_detection_cannot_create_recovery_plan(scope, approved):
    candidate = report(root(scope=scope, incident_cause_certificate=False))
    plan = build_recovery_plan(candidate, tenant_id="tenant", incident_id="incident",
                               approval_present=approved)
    assert plan.decision == "BLOCKED"
    assert plan.steps == ()
    assert "SCOPED_OBSERVATION_NOT_RECOVERY_CAUSE" in plan.blocked_reasons


def test_mixed_scoped_and_legacy_cause_cannot_create_complete_plan():
    candidate = report(root("legacy"), root("local", scope="observed_operation_given_realized_inputs"))
    plan = build_recovery_plan(candidate, tenant_id="tenant", incident_id="incident")
    assert plan.decision == "BLOCKED"
    assert not plan.steps


def test_explicit_noncertificate_blocks_even_if_scope_is_omitted():
    plan = build_recovery_plan(report(root(incident_cause_certificate=False)),
                               tenant_id="tenant", incident_id="incident")
    assert plan.decision == "BLOCKED"


def test_legacy_report_preserves_existing_nonexecuting_plan():
    candidate = report(root())
    plan = build_recovery_plan(candidate, tenant_id="tenant", incident_id="incident")
    assert plan.steps
    assert not plan.blocked_reasons
    assert plan.steps[0].target_service == "target"


def test_workbench_preserves_scoped_observation_but_denies_recovery():
    from uuid import uuid4
    from backend.workbench import project_hypotheses, _project_recommendations

    ev = uuid4()
    row = {
        "cause": "application_failure", "service": "target", "status": "SUPPORTED",
        "role": "ROOT_CAUSE", "scope": "observed_operation_given_realized_inputs",
        "incident_cause_certificate": False, "supporting_evidence_ids": [str(ev)],
        "counter_evidence_ids": [], "recommendation": {
            "fault_class": "application_failure", "target_service": "target",
            "auto_execute": False, "action_objective": "Inspect",
            "supporting_evidence_ids": [str(ev)],
        },
    }
    claims, incomplete = project_hypotheses([row], {ev})
    assert not incomplete
    assert claims[0]["role"] == "SYMPTOM" and claims[0]["status"] == "SUPPORTED"
    assert claims[0]["scope"] == row["scope"]
    assert claims[0]["incident_cause_certificate"] is False
    assert _project_recommendations([row], {ev}) == []
    stale, incomplete = project_hypotheses([row], {ev}, usable_ids=set())
    assert incomplete and stale[0]["status"] == "INSUFFICIENT_EVIDENCE"
    wrong, incomplete = project_hypotheses([{**row, "scope": "unknown"}], {ev})
    assert incomplete and wrong[0]["role"] == "INSUFFICIENT_EVIDENCE"
    assert "scope" not in wrong[0]
    legacy = {k: v for k, v in row.items() if k not in {"scope", "incident_cause_certificate"}}
    assert _project_recommendations([legacy], {ev})
