"""Native rejected transactions do not establish a whole-incident cause."""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from backend.investigator.adaptive_robust import _certify_root_causes
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.recovery_planner import build_recovery_plan
from backend.investigator.runtime_causal import _actionable_report_roots


@pytest.mark.parametrize(('summary', 'reason'), [
    ({'root_set_scope':'observed_local_postgresql_failures','root_set_complete':False},
     'POSTGRESQL_TERMINAL_OBSERVATION_NOT_WHOLE_INCIDENT'),
    ({'postgresql_terminal_observations':[{'service':'store','sqlstate':'55P03'}]},
     'POSTGRESQL_TERMINAL_OBSERVATION_NOT_WHOLE_INCIDENT'),
    ({'unresolved_postgresql_attempts':[{'service':'store'}]},
     'UNRESOLVED_POSTGRESQL_TERMINAL_ATTEMPTS'),
    ({'recovered_postgresql_attempts':[{'service':'store'}]},
     'RECOVERED_POSTGRESQL_ATTEMPTS_NOT_WHOLE_INCIDENT'),
])
def test_terminal_local_observation_blocks_whole_authority_even_with_independent_root(summary, reason):
    now=datetime(2026,12,1,12,tzinfo=UTC)
    ev=build_evidence_record(source_kind='resource_queue_metrics', target_service='worker',
                             source_id='collector',evidence_id='actual-queue',payload={'saturated':True},
                             observed_at=now,ingested_at=now)
    root={'service':'worker','fault_class':'resource_pressure','supporting_evidence_ids':['actual-queue']}
    report=SimpleNamespace(decision='RECOMMEND_RECOVERY',abstention_reasons=(),hypotheses=(),
                           dependency_edges=(),root_causes=(root,),evidence_summary=summary)
    plan=build_recovery_plan(report,tenant_id='tenant',incident_id='incident',approval_present=True)
    assert plan.decision=='BLOCKED' and not plan.steps
    assert reason in plan.blocked_reasons
    cert, _, status=_certify_root_causes(report,[ev],now)
    assert cert==(root,) and status=='PARTIALLY_CERTIFIED_DIRECT'
    assert _actionable_report_roots(report)==()
