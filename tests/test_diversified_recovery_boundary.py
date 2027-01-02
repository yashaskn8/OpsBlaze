"""An unprofiled evidence portfolio is not a whole-incident recovery proof."""
from types import SimpleNamespace

import pytest

from backend.investigator.recovery_planner import build_recovery_plan


@pytest.mark.parametrize('approval', [False, True])
def test_diversified_evidence_does_not_authorize_whole_incident_recovery(approval):
    rep = SimpleNamespace(
        decision='RECOMMEND_RECOVERY', abstention_reasons=(), dependency_edges=(),
        root_causes=({'service': 'queue', 'fault_class': 'resource_pressure',
                      'supporting_evidence_ids': ['measured-queue']},),
        evidence_summary={'diversified_crosscheck_scope': 'observed_unprofiled_operational_evidence',
                          'root_set_complete': False},
    )
    plan = build_recovery_plan(rep, tenant_id='tenant', incident_id='incident', approval_present=approval)
    assert plan.decision == 'BLOCKED' and not plan.steps
    assert 'UNPROFILED_OPERATIONAL_SCOPE_NOT_COMPLETE' in plan.blocked_reasons


@pytest.mark.parametrize('approval', [False, True])
def test_observed_dependency_rejection_without_closed_cause_blocks_plan(approval):
    rep = SimpleNamespace(
        decision='RECOMMEND_RECOVERY', abstention_reasons=(), dependency_edges=(),
        root_causes=({'service': 'queue', 'fault_class': 'resource_pressure',
                      'supporting_evidence_ids': ['measured-queue']},),
        evidence_summary={'root_set_scope': 'observed_dependency_rejection_incomplete_cause',
                          'unresolved_observed_dependency_rejections': [{'service': 'caller'}],
                          'root_set_complete': False},
    )
    plan = build_recovery_plan(rep, tenant_id='tenant', incident_id='incident', approval_present=approval)
    assert plan.decision == 'BLOCKED' and not plan.steps
    assert 'UNRESOLVED_OBSERVED_DEPENDENCY_REJECTION' in plan.blocked_reasons
