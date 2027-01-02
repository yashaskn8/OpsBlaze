"""Exposed development specification for local functional witnesses, not unseen qualification."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 1, 13, tzinfo=UTC)
METRIC = "timeseries_metrics"
VIOLATION = "returned_value_violates_supplied_equality_contract"
EXCEPTION = "local_invocation_terminated_by_observed_exception"
DEPENDENCY = "failed_invocation_with_failed_dependency_attempt"
RESILIENT = "retry_succeeded_and_returned_value_satisfied_contract"


def rec(payload, eid="local", source="instrument", service="ledger", stamp=0, state="OBSERVED"):
    time = NOW + timedelta(seconds=stamp)
    return build_evidence_record(source_kind=METRIC, target_service=service,
                                 source_id=source, observed_at=time, ingested_at=time,
                                 payload=payload, availability=state, evidence_id=eid)


def trial(identifier="a", expected=7, actual=3):
    return {"trial_id": identifier, "operation": "allocate", "expected": expected, "actual": actual}


def payload(*values, executions=None):
    return {
        "functional_observations": list(values),
        "attempted_sample_count": len(values) if executions is None else len(executions),
        "completed_sample_count": len(values),
        "contract_failures": sum(type(x["expected"]) is bool and type(x["actual"]) is not bool
                                 or type(x["expected"]) is not bool and type(x["actual"]) is bool
                                 or x["expected"] != x["actual"] for x in values),
        **({"execution_observations": executions} if executions is not None else {}),
    }


def evaluate(*rows):
    return analyze_operational_evidence(rows, now=NOW, include_compositional_findings=True)


def effects(report):
    return {f["effect"] for f in report.evidence_summary["compositional_findings"]["supported_local_findings"]}


def observations(report, label):
    return [f for f in report.evidence_summary["compositional_findings"]["local_observations"]
            if f.get("observation") == label]


@pytest.mark.parametrize("expected,actual", [(7,3), (True,1), (2**53+1, float(2**53)), ("x","y")])
def test_individual_result_disagreement_is_checked_not_trusted_as_a_root(expected, actual):
    a = rec(payload(trial(expected=expected, actual=actual)))
    candidate = evaluate(a)
    base = analyze_operational_evidence([a], now=NOW)
    assert candidate.root_causes == base.root_causes == ()
    assert base.decision == candidate.decision
    assert effects(candidate) == {VIOLATION}
    assert candidate.evidence_summary["compositional_findings"]["complete_explanation"] is None


@pytest.mark.parametrize("edit", [
    {"contract_failures": 0},
    {"completed_sample_count": True},
    {"completed_sample_count": 2},
    {"attempted_sample_count": 0},
    {"attempted_sample_count": 65},
    {"functional_observations": [trial(), trial()]},
    {"functional_observations": [{"trial_id": "a", "operation": "allocate", "expected": 7}]},
    {"functional_observations": [trial(expected=[7],actual=[3])]},
])
def test_malformed_counts_duplicates_and_unsupported_contracts_withhold_local_claim(edit):
    bad = payload(trial())
    bad.update(edit)
    assert effects(evaluate(rec(bad))) == set()


def test_aggregate_only_number_and_matching_equality_cannot_support_violation():
    assert effects(evaluate(rec({"contract_failures": 4}))) == set()
    assert effects(evaluate(rec(payload(trial(actual=7))))) == set()


def test_cross_source_trial_identity_conflict_is_not_multiple_votes():
    a = rec(payload(trial()), eid="first", source="instrument-a")
    b = rec(payload(trial(actual=7)), eid="second", source="instrument-b")
    assert effects(evaluate(a,b)) == set()
    duplicate = rec(payload(trial()), eid="third", source="instrument-b")
    r = evaluate(a, duplicate)
    verdicts = r.evidence_summary["compositional_findings"]["supported_local_findings"]
    assert len(verdicts) == 1
    assert verdicts[0]["trial_ids"] == ["a"]
    assert verdicts[0]["supporting_evidence_ids"] == ["first","third"]


def test_newer_missing_receipt_blocks_same_stream_but_not_other_service():
    a = rec(payload(trial()), stamp=-1)
    b = rec({}, eid="masked", state="MISSING")
    c = rec(payload(trial(identifier="c")), service="billing", eid="remote")
    r = evaluate(a,b,c)
    found = r.evidence_summary["compositional_findings"]["supported_local_findings"]
    assert [(f["service"],f["effect"]) for f in found] == [("billing",VIOLATION)]


def execution(outcome="RETURNED", attempts=None, identifier="a", exception=None):
    return {"trial_id": identifier, "operation": "allocate", "outcome": outcome,
            "dependency_attempts": [] if attempts is None else attempts,
            **({"exception_type": exception} if exception else {})}


def group(*outcomes):
    return {"call_id": "c1", "service": "inventory",
            "attempts": [{"span_id": f"s{i}", "outcome": out} for i,out in enumerate(outcomes)]}


def test_real_execution_shapes_keep_failure_effect_and_propagation_distinct():
    direct = payload(executions=[execution("EXCEPTION", exception="IntegrityError")])
    assert effects(evaluate(rec(direct))) == {EXCEPTION}
    indirect = payload(executions=[execution("DEPENDENCY_FAILURE", [group("FAILED")])])
    report = evaluate(rec(indirect))
    assert effects(report) == set()
    assert len(observations(report, DEPENDENCY)) == 1
    attempted = payload(executions=[execution("EXCEPTION", [group("FAILED")], exception="ValueError")])
    assert effects(evaluate(rec(attempted))) == set()


def test_successful_retry_requires_same_logical_dependency_call_and_correct_result():
    correct = trial(actual=7)
    observed_retry = [execution(attempts=[group("FAILED","RETURNED")])]
    assert len(observations(evaluate(rec(payload(correct, executions=observed_retry))), RESILIENT)) == 1
    assert not observations(evaluate(rec(payload(trial(),executions=observed_retry))), RESILIENT)
    observed_bad = [execution(attempts=[group("RETURNED","FAILED")])]
    assert not observations(evaluate(rec(payload(correct,executions=observed_bad))), RESILIENT)


def test_execution_alias_cannot_contradict_returned_value_contract():
    e = execution()
    e["actual"] = 7
    observed = payload(trial(), executions=[e])
    assert effects(evaluate(rec(observed))) == set()


def test_cross_service_attempt_identity_reuse_cannot_manufacture_independent_retries():
    complete = trial(actual=7)
    attempts = [execution(attempts=[group("FAILED", "RETURNED")])]
    a, b = rec(payload(complete, executions=attempts)), rec(payload(complete, executions=attempts), eid="remote", service="remote")
    assert not observations(evaluate(a,b), RESILIENT)


def test_exception_termination_after_returned_child_does_not_certify_incident_origin():
    exc = execution("EXCEPTION", [group("RETURNED")], exception="ValueError")
    r = evaluate(rec(payload(executions=[exc])))
    assert effects(r) == {EXCEPTION}
    assert not r.root_causes and not r.recommendations
    assert r.evidence_summary["compositional_findings"]["complete_explanation"] is None
