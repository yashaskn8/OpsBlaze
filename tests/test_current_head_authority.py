"""An unresolved current collector head cannot grant whole-incident authority."""
from types import SimpleNamespace

import pytest

from backend.investigator.diagnosis_scope import incomplete_scope_reasons
from backend.investigator.recovery_planner import build_recovery_plan


@pytest.mark.parametrize('summary', [
    {'root_set_scope': 'unresolved_current_direct_measurements'},
    {'unresolved_direct_measurement_heads': [{'service':'queue','source_kind':'resource_queue_metrics'}]},
    {'root_set_scope': 'observed_direct_transition_incomplete_cause',
     'unresolved_direct_measurement_heads': [{'service':'queue'}]},
])
@pytest.mark.parametrize('approval', [False, True])
def test_current_unresolved_head_blocks_independent_recovery_plan(summary, approval):
    report = SimpleNamespace(decision='RECOMMEND_RECOVERY', abstention_reasons=(), dependency_edges=(),
        root_causes=({'service':'db','fault_class':'database_contention',
                      'supporting_evidence_ids':['current-local-db-lock']},), evidence_summary=summary)
    plan=build_recovery_plan(report, tenant_id='tenant', incident_id='incident', approval_present=approval)
    assert plan.decision=='BLOCKED' and not plan.steps
    assert 'UNRESOLVED_CURRENT_DIRECT_MEASUREMENTS' in plan.blocked_reasons
    assert 'UNRESOLVED_CURRENT_DIRECT_MEASUREMENTS' in incomplete_scope_reasons(summary)


@pytest.mark.parametrize('scope', ['observed_local_database_capacity_failure', 'unknown_scope', None])
def test_single_scope_marker_blocks_certification_and_runtime_authority(scope):
    from datetime import UTC, datetime
    from backend.investigator.adaptive_robust import _certify_root_causes
    from backend.investigator.evidence_model import build_evidence_record
    from backend.investigator.runtime_causal import _actionable_report_roots
    now=datetime(2026,12,1,12,tzinfo=UTC)
    e=build_evidence_record(source_kind='resource_queue_metrics', target_service='worker',
                            source_id='collector', evidence_id='observed', payload={'saturated':True},
                            observed_at=now, ingested_at=now)
    root={'service':'worker','fault_class':'resource_pressure','scope':scope,
          'supporting_evidence_ids':['observed']}
    report=SimpleNamespace(decision='RECOMMEND_RECOVERY', abstention_reasons=(), hypotheses=(),
                           dependency_edges=(), root_causes=(root,), evidence_summary={})
    # A scoped receipt may describe a real local observation; its scope key
    # alone is sufficient to prohibit promotion even when a flag is omitted.
    assert build_recovery_plan(report,tenant_id='tenant',incident_id='incident').decision=='BLOCKED'
    assert _certify_root_causes(report,[e],now)[0]==()
    assert _actionable_report_roots(report)==()
    legacy={k:v for k,v in root.items() if k!='scope'}
    report.root_causes=(legacy,)
    assert _certify_root_causes(report,[e],now)[0]==(legacy,)
    assert _actionable_report_roots(report)==(legacy,)
