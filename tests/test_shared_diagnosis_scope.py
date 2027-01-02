"""Incomplete observation scope does not become complete recovery authority."""
from types import SimpleNamespace

import pytest

from backend.investigator.recovery_planner import build_recovery_plan


@pytest.mark.parametrize('summary,reason', [
    ({'observation_roster_scope':'prospectively_declared_current_local_measurements',
      'observation_roster_complete':True, 'observation_roster_status':'OBSERVED_SCOPE_FAULT'},
     'DECLARED_OBSERVATION_SCOPE_NOT_WHOLE_INCIDENT'),
    ({'observation_roster_scope':'prospectively_declared_current_local_measurements',
      'observation_roster_complete':False, 'observation_roster_status':'OBSERVED_SCOPE_INCOMPLETE'},
     'DECLARED_OBSERVATION_SCOPE_NOT_WHOLE_INCIDENT'),
    ({'root_set_scope':'observed_direct_transition_incomplete_cause'},
     'UNRESOLVED_DIRECT_MEASUREMENT_TRANSITION'),
    ({'unresolved_direct_measurement_transitions':[{'service':'storage'}]},
     'UNRESOLVED_DIRECT_MEASUREMENT_TRANSITION'),
])
@pytest.mark.parametrize('approval',[False, True])
def test_incomplete_scope_blocks_plan_even_with_valid_independent_root(summary, reason, approval):
    report = SimpleNamespace(decision='RECOMMEND_RECOVERY', abstention_reasons=(), dependency_edges=(),
        root_causes=({'service':'db','fault_class':'database_contention',
                      'supporting_evidence_ids':['measured-actual-lock']},), evidence_summary=summary)
    p=build_recovery_plan(report,tenant_id='tenant',incident_id='incident',approval_present=approval)
    assert p.decision=='BLOCKED' and not p.steps and reason in p.blocked_reasons


def test_combined_scope_reasons_preserve_legacy_codes_and_do_not_treat_generic_flag_as_new_policy():
    from backend.investigator.diagnosis_scope import incomplete_scope_reasons
    assert incomplete_scope_reasons(None)==()
    assert incomplete_scope_reasons({'root_set_complete':False})==()
    reasons=incomplete_scope_reasons({
        'required_probe_observation_complete':False,
        'disputed_direct_mechanisms':['db'],
        'functional_crosscheck_scope':'observed_unprofiled_local_integer_operations',
        'diversified_crosscheck_scope':'observed_unprofiled_operational_evidence',
        'unresolved_observed_dependency_rejections':[{'service':'api'}],
        'observation_roster_scope':'prospectively_declared_current_local_measurements',
        'unresolved_direct_measurement_transitions':[{'service':'queue'}],
    })
    assert set(reasons)=={
        'REQUIRED_FUNCTIONAL_OBSERVATION_MISSING', 'UNRESOLVED_DIRECT_MEASUREMENT_CONFLICT',
        'UNPROFILED_FUNCTIONAL_SCOPE_NOT_COMPLETE', 'UNPROFILED_OPERATIONAL_SCOPE_NOT_COMPLETE',
        'UNRESOLVED_OBSERVED_DEPENDENCY_REJECTION', 'DECLARED_OBSERVATION_SCOPE_NOT_WHOLE_INCIDENT',
        'UNRESOLVED_DIRECT_MEASUREMENT_TRANSITION',
    }
    assert len(reasons)==7
