"""Regression: one unique recovery step per service/mechanism and true service ordering."""
from types import SimpleNamespace

from backend.investigator.recovery_planner import build_recovery_plan, verify_recovery_plan_integrity


def root(service, fault="application_failure", refs=("receipt",)):
    return dict(service=service, fault_class=fault, supporting_evidence_ids=refs)


def plan(*rows, edges=()):
    rep = SimpleNamespace(decision="RECOMMEND_RECOVERY", abstention_reasons=(),
                          root_causes=rows, dependency_edges=edges)
    return build_recovery_plan(rep, tenant_id="tenant", incident_id="incident")


def dependency_conditions(step):
    return [p for p in step.preconditions if p.startswith("Upstream/downstream root ")]


def test_multiple_mechanisms_never_require_a_later_service_to_be_recovered_first():
    rows = (
        root("api"), root("db", "application_failure"), root("db", "configuration_mismatch"),
        root("db", "resource_pressure"), root("other"),
    )
    result = plan(*rows, edges=(["api", "db"], ["other", "db"]))
    assert result.decision == "READY_FOR_APPROVAL"
    assert [s.target_service for s in result.steps] == ["db", "db", "db", "api", "other"]
    assert all(dependency_conditions(s) == [] for s in result.steps[:3])
    assert dependency_conditions(result.steps[3]) == ["Upstream/downstream root db stabilized or independent"]
    assert dependency_conditions(result.steps[4]) == [
        "Upstream/downstream root db stabilized or independent",
        "Upstream/downstream root api stabilized or independent",
    ]
    assert verify_recovery_plan_integrity(result, incident_id="incident")


def test_repeated_equivalent_root_receipts_do_not_create_duplicate_recovery_steps():
    a = root("api", refs=["r2", "r1", "r1"])
    b = root("api", refs=("r1", "r2"))
    single = plan(a)
    multiple = plan(a, b, a)
    assert multiple == single
    assert len(multiple.steps) == len({s.idempotency_key for s in multiple.steps}) == 1


def test_disagreeing_receipt_sets_for_same_root_fail_closed():
    result = plan(root("api", refs=["r1"]), root("api", refs=["r2"]))
    assert result.decision == "BLOCKED" and not result.steps
    assert "CONFLICTING_ROOT_EVIDENCE:api:application_failure" in result.blocked_reasons


def test_string_is_not_a_valid_list_of_source_evidence_references():
    result = plan(root("api", refs="receipt"))
    assert result.decision == "BLOCKED" and not result.steps
    assert "INVALID_EVIDENCE_REFS:api:application_failure" in result.blocked_reasons


def test_missing_required_functional_observation_blocks_a_partial_typed_plan():
    rep = SimpleNamespace(
        decision="RECOMMEND_RECOVERY", abstention_reasons=(),
        root_causes=(root("db", "database_contention"),), dependency_edges=(),
        evidence_summary={"required_probe_observation_complete": False},
    )
    result = build_recovery_plan(rep, tenant_id="tenant", incident_id="incident")
    assert result.decision == "BLOCKED" and not result.steps
    assert "REQUIRED_FUNCTIONAL_OBSERVATION_MISSING" in result.blocked_reasons
    rep.evidence_summary["required_probe_observation_complete"] = True
    assert build_recovery_plan(rep, tenant_id="tenant", incident_id="incident").steps
