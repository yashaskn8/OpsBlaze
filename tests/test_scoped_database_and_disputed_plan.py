from types import SimpleNamespace
from uuid import uuid4

from backend.workbench import project_hypotheses, _project_recommendations
from backend.investigator.recovery_planner import build_recovery_plan


def test_measured_local_database_failure_is_visible_without_postgres_recovery_plan():
    eid = uuid4()
    scope = "observed_local_database_concurrency_failure"
    stored = dict(cause="database_contention", service="sqlite-local", role="ROOT_CAUSE",
                  status="SUPPORTED", scope=scope, incident_cause_certificate=False,
                  supporting_evidence_ids=[str(eid)], counter_evidence_ids=[],
                  recommendation=dict(fault_class="database_contention",
                                      target_service="sqlite-local", auto_execute=False,
                                      action_objective="Inspect lock", supporting_evidence_ids=[str(eid)]))
    displayed, incomplete = project_hypotheses([stored], {eid})
    assert not incomplete
    assert displayed[0]["scope"] == scope and displayed[0]["role"] == "SYMPTOM"
    assert displayed[0]["status"] == "SUPPORTED"
    assert _project_recommendations([stored], {eid}) == []
    rep = SimpleNamespace(decision="RECOMMEND_RECOVERY", abstention_reasons=(),
                          dependency_edges=(), root_causes=(
                              {"service":"sqlite-local", "fault_class":"database_contention",
                               "scope":scope, "incident_cause_certificate":False,
                               "supporting_evidence_ids":[str(eid)]},))
    assert build_recovery_plan(rep, tenant_id="t", incident_id="i").decision == "BLOCKED"


def test_independently_supported_typed_root_does_not_authorize_plan_with_disputed_mechanism():
    rep = SimpleNamespace(decision="RECOMMEND_RECOVERY", abstention_reasons=(),
                          dependency_edges=(), root_causes=(
                              {"service":"db", "fault_class":"database_contention",
                               "supporting_evidence_ids":["local-measured"]},),
                          evidence_summary={"disputed_direct_mechanisms":{"db":["resource_pressure"]}})
    plan = build_recovery_plan(rep, tenant_id="t", incident_id="i", approval_present=True)
    assert plan.decision == "BLOCKED" and not plan.steps
    assert "UNRESOLVED_DIRECT_MEASUREMENT_CONFLICT" in plan.blocked_reasons


def test_unprofiled_crosscheck_cannot_promote_typed_partial_root_to_complete_plan():
    rep = SimpleNamespace(
        decision="RECOMMEND_RECOVERY", abstention_reasons=(), dependency_edges=(),
        root_causes=({"service": "db", "fault_class": "database_contention",
                     "supporting_evidence_ids": ["actual-lock"]},),
        evidence_summary={"functional_crosscheck_scope": "observed_unprofiled_local_integer_operations",
                          "root_set_complete": False},
    )
    result = build_recovery_plan(rep, tenant_id="t", incident_id="i", approval_present=True)
    assert result.decision == "BLOCKED" and not result.steps
    assert "UNPROFILED_FUNCTIONAL_SCOPE_NOT_COMPLETE" in result.blocked_reasons
