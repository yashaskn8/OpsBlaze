"""Exposed binding semantics: completed local computations versus transport outcomes."""
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence, infer_request_origins
from backend.investigator.direct_fault_evidence import direct_failure_witnesses
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 1, 13, tzinfo=UTC)


def receipt(kind,service,payload,eid):
    return build_evidence_record(source_kind=kind,target_service=service,source_id=kind,
                                 payload=payload,evidence_id=eid,observed_at=NOW,ingested_at=NOW)


def metric(*, tid="inner", binding=None, actual=8, expected=7, malformed=None):
    scope={"trace_id":"t", "span_id":"http", "started_ns":10, "ended_ns":20} if binding is None else binding
    sample={"trial_id":tid,"operation":"subtotal","expected":expected,"actual":actual,
            "equality_contract":{"operator":"sum","operands":[3,4]}, "enclosing_span":deepcopy(scope)}
    execution={"trial_id":tid,"operation":"subtotal","outcome":"RETURNED",
               "dependency_attempts":[], "enclosing_span":deepcopy(scope)}
    if malformed:
        malformed(sample,execution)
    # A separate observed transport failure and independently witnessed
    # pure local operation are different invocation identities.
    wrapper = {"trial_id":"http","operation":"transport","outcome":"EXCEPTION",
               "exception_type":"ValueError","dependency_attempts":[]}
    if tid == "http":
        rows=[execution]
    else:
        rows=[execution,wrapper]
    return receipt("timeseries_metrics","checkout",{
        "attempted_sample_count":len(rows),"completed_sample_count":1,"contract_failures":int(expected!=actual),
        "functional_observations":[sample],"execution_observations":rows,
    },"metric")


def trace(*, svc="checkout", outcome="local_exception", start=0,end=30,children=None,extra=()):
    root={"trace_id":"t","span_id":"http","parent_span_id":None,"service":svc,
          "started_ns":start,"ended_ns":end,"outcome":outcome,"status_code":503 if outcome!="success" else 200,
          "child_span_ids":children or [],"failed_dependency_span_ids":[],"contract_violations":0}
    return receipt("distributed_traces",svc,{"spans":[root,*extra]},"trace")


def run(*rows):
    return direct_failure_witnesses(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))


def test_distinct_measured_operation_mismatch_with_failed_wrapper():
    rows=[metric(),trace()]
    w=run(*rows)["confirmed"]["checkout"]
    assert len(w)==1 and w[0]["trial_id"]=="inner"
    assert w[0]["mechanism"]=="observed_conditional_operation_mismatch"
    assert w[0]["supporting_evidence_ids"]==["metric","trace"]
    assert w[0]["enclosing_span_id"]=="http"
    report=analyze_operational_evidence(rows,now=NOW)
    assert report.root_causes and report.root_causes[0]["service"]=="checkout"
    assert report.root_causes[0]["supporting_evidence_ids"]==["metric","trace"]
    assert report.evidence_summary["root_set_complete"] is False
    assert not report.recommendations


def test_same_span_returned_result_cannot_contradict_observed_transport():
    m=metric(tid="http",malformed=lambda s,e:(s.pop("enclosing_span"),e.pop("enclosing_span")))
    assert not run(m,trace())["confirmed"]
    assert not run(metric(tid="http"),trace())["confirmed"]


@pytest.mark.parametrize("binding",[
    {"trace_id":"other","span_id":"http","started_ns":10,"ended_ns":20},
    {"trace_id":"t","span_id":"missing","started_ns":10,"ended_ns":20},
    {"trace_id":"t","span_id":"http","started_ns":10,"ended_ns":31},
    {"trace_id":"t","span_id":"http","started_ns":True,"ended_ns":20},
    {"trace_id":"t","span_id":"http","started_ns":20,"ended_ns":20},
    {"trace_id":"t","span_id":"http","started_ns":0,"ended_ns":30},
    {"trace_id":"t","span_id":"http","started_ns":10,"ended_ns":20,"unproved":True},
])
def test_malformed_unbound_or_noncontained_interval_cannot_promote(binding):
    assert not run(metric(binding=binding),trace())["confirmed"]


def test_enclosing_capture_must_be_present_complete_and_service_bound():
    m=metric()
    assert not run(m)["confirmed"]
    assert not run(m,trace(svc="data"))["confirmed"]
    assert not run(m,trace(children=["missing"]))["confirmed"]


def test_bound_result_and_execution_must_agree_and_be_pure_local():
    assert not run(metric(malformed=lambda s,e:e.pop("enclosing_span")),trace())["confirmed"]
    assert not run(metric(malformed=lambda s,e:e["enclosing_span"].update(ended_ns=21)),trace())["confirmed"]
    def child(s,e):
        e["dependency_attempts"]=[{"call_id":"c","service":"remote",
                                   "attempts":[{"span_id":"unobserved","outcome":"RETURNED"}]}]
    assert not run(metric(malformed=child),trace())["confirmed"]


def test_a_distinct_computation_id_is_not_another_actual_transport_span():
    child={"trace_id":"t","span_id":"inner","parent_span_id":"http","service":"other",
           "started_ns":5,"ended_ns":25,"outcome":"success","status_code":200,
           "child_span_ids":[],"failed_dependency_span_ids":[],"contract_violations":0}
    assert not run(metric(),trace(children=["inner"],extra=[child]))["confirmed"]


def test_clean_inner_arithmetic_and_wrapper_rejection_do_not_invent_direct_mismatch():
    assert not run(metric(actual=7),trace())["confirmed"]


def test_distinct_inner_identity_cannot_be_reused_across_services():
    original = metric()
    other_payload = deepcopy(original.payload)
    for row in other_payload["functional_observations"] + other_payload["execution_observations"]:
        if row["trial_id"] == "http":
            row["trial_id"] = "other-http"
        if "enclosing_span" in row:
            row["enclosing_span"].update(trace_id="other-t",span_id="other-http")
    other_metric = receipt("timeseries_metrics","other",other_payload,"other-metric")
    other_trace = deepcopy(trace(svc="other").payload)
    other_trace["spans"][0].update(trace_id="other-t",span_id="other-http")
    other_capture=receipt("distributed_traces","other",other_trace,"other-trace")
    assert not run(original,trace(),other_metric,other_capture)["confirmed"]


def test_structural_capture_with_unexplained_wrapper_failure_still_binds_inner_callback():
    # Actual transport may reject the result by an output guard rather than
    # raising an application exception; no claim explains that rejection.
    raw=metric().payload
    raw["attempted_sample_count"]=1
    raw["execution_observations"]=raw["execution_observations"][:1]
    m=receipt("timeseries_metrics","checkout",raw,"metric")
    t=trace(outcome="other_failure")
    verified=infer_request_origins([m,t],[m,t],now=NOW)
    assert verified["status"]=="INCOMPLETE_CAPTURE"
    assert verified["unresolved_requests"][0]["reasons"]==["UNEXPLAINED_FAILED_OPERATION"]
    assert run(m,t)["confirmed"]["checkout"][0]["enclosing_span_id"]=="http"
    # A real missing child remains a structural gap and withholds binding.
    assert not run(m,trace(outcome="other_failure",children=["unseen"]))["confirmed"]


def test_clean_required_operation_uses_same_exact_enclosing_trace_proof():
    from backend.investigator.direct_fault_evidence import verified_current_trials

    m,t=metric(actual=7),trace()
    def qualified(*rows):
        return verified_current_trials(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))
    checked=qualified(m,t)
    assert set(checked)=={("checkout","inner")}
    assert checked[("checkout","inner")][1]=={"metric","trace"}
    assert checked[("checkout","inner")][0].arithmetic_violation is False
    assert qualified(m)=={}
    assert qualified(m,trace(children=["missing"]))=={}


def test_bad_arithmetic_and_conflicting_same_span_clean_result_do_not_meet_completion():
    from backend.investigator.direct_fault_evidence import verified_current_trials

    wrong=metric(actual=8,expected=8)
    old=metric(tid="http",actual=7,malformed=lambda s,e:(s.pop("enclosing_span"),e.pop("enclosing_span")))
    for m in (wrong,old):
        rows=[m,trace()]
        assert not verified_current_trials(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))
