"""Development controls for the local operation detector (not unseen qualification)."""
from datetime import UTC, datetime

import pytest

from backend.investigator.causal_engine import infer_request_origins
from backend.investigator.direct_fault_evidence import direct_failure_witnesses
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 1, 13, tzinfo=UTC)


def make(kind, service, payload, eid=None):
    return build_evidence_record(source_kind=kind, target_service=service, source_id=kind,
                                 evidence_id=eid, observed_at=NOW, ingested_at=NOW, payload=payload)


def metric(service, tid, expected=None, actual=None, *, contract=None, groups=None,
           outcome="RETURNED", elapsed=None, limit=None, eid=None):
    sample = {"trial_id":tid, "operation":"evaluate", "expected":expected, "actual":actual}
    if contract is not None:
        sample["equality_contract"] = contract
    if elapsed is not None:
        sample.update(elapsed_ns=elapsed,limit_ns=limit)
    completed = int(outcome == "RETURNED")
    row = {"trial_id":tid, "operation":"evaluate", "outcome":outcome, "dependency_attempts":groups or []}
    if outcome == "EXCEPTION":
        row["exception_type"] = "ValueError"
    return make("timeseries_metrics",service,{
        "attempted_sample_count":1, "completed_sample_count":completed,
        "functional_observations":[sample] if completed else [],
        "contract_failures":int(bool(completed and actual != expected)),
        "execution_observations":[row],
    }, eid)


def span(svc,i,parent=None, *, outcome="success", children=None, failed=None, start=0,end=100_000_000,budget=None):
    return {"trace_id":"request", "span_id":i,"parent_span_id":parent,"service":svc,"started_ns":start,"ended_ns":end,
            "status_code":200 if outcome=="success" else 503,"outcome":outcome,
            "child_span_ids":children or [], "failed_dependency_span_ids":failed or [], "contract_violations":0,
            **({"budget_ms":budget} if budget is not None else {})}


def trace(*rows):
    return make("distributed_traces",rows[0]["service"], {"spans":list(rows)})


def run(*recs):
    return direct_failure_witnesses(recs,recs,now=NOW,request_origins=infer_request_origins(recs,recs,now=NOW))


@pytest.mark.parametrize("op,operands,result",[
    ("identity",[7],7),("sum",[4,3,-2],5),("product",[2,3,4],24),("difference",[9,2],7),
])
def test_actual_conditional_result_mismatch_detected_without_claiming_trace_complete(op,operands,result):
    r = metric("compute","span",expected=result,actual=result+1,contract={"operator":op,"operands":operands},eid="m")
    c = run(r)["confirmed"]
    assert set(c)=={"compute"}
    assert c["compute"][0]["mechanism"]=="observed_conditional_operation_mismatch"
    assert c["compute"][0]["supporting_evidence_ids"]==["m"]


@pytest.mark.parametrize("contract,expected,actual",[
    (None,5,6),
    ({"operator":"sum","operands":[3,4]},5,6),
    ({"operator":"sum","operands":[3,2]},5,5),
    ({"operator":"sum","operands":[True,2]},3,4),
    ({"operator":"identity","operands":[1,2]},1,2),
    ({"operator":"eval","operands":[5]},5,6),
    ({"operator":"product","operands":[2**63-1,2]},2**63,0),
])
def test_count_hints_wrong_arithmetic_and_clean_or_invalid_trials_do_not_confirm(contract,expected,actual):
    assert not run(metric("compute","span",expected,actual,contract=contract))["confirmed"]


def group(svc, ident, outcome="FAILED", prior=None):
    attempts=[{"span_id":prior,"outcome":"FAILED"}] if prior else []
    attempts.append({"span_id":ident,"outcome":outcome})
    return {"service":svc,"call_id":"unique-call","attempts":attempts}


def test_exception_confirmed_only_with_actual_terminal_failed_path():
    local=metric("child","c",outcome="EXCEPTION")
    parent=metric("parent","p",outcome="DEPENDENCY_FAILURE",groups=[group("child","c")])
    child_span=span("child","c","p",outcome="local_exception")
    upstream=span("parent","p",outcome="dependency_rejection",children=["c"],failed=["c"])
    assert run(local,parent,trace(upstream,child_span))["unresolved"][0]["mechanism"]=="observed_exception_with_failed_request_lineage"
    assert not run(local,parent,trace(upstream,child_span))["confirmed"]
    assert not run(local,parent)["confirmed"]
    assert not run(local,trace(upstream,child_span))["confirmed"]


def test_successful_retry_is_not_failed_incident_origin():
    bad=metric("child","c",outcome="EXCEPTION")
    parent=metric("parent","p",1,1,groups=[group("child","d","RETURNED",prior="c")])
    rows=[span("parent","p",children=["c","d"]),span("child","c","p",outcome="local_exception"),
          span("child","d","p")]
    assert not run(bad,parent,trace(*rows))["confirmed"]


def test_nonchild_latency_requires_actual_complete_trace_and_measured_bound():
    local=metric("child","c",1,1,elapsed=99_000_000,limit=20_000_000)
    r=trace(span("child","c",budget=20))
    c=run(local,r)["unresolved"]
    assert c[0]["mechanism"]=="observed_local_elapsed_bound_violation"
    assert not run(local)["confirmed"]
    assert not run(local,trace(span("child","c",budget=50)))["confirmed"]


def test_tied_versions_and_conflicting_trials_are_not_votes():
    a=metric("s","c",5,6,contract={"operator":"identity","operands":[5]},eid="a")
    b=metric("s","c",5,5,contract={"operator":"identity","operands":[5]},eid="b")
    assert not run(a,b)["confirmed"]


def test_child_probe_is_bound_to_exact_attempt_and_service():
    local=metric("child","c",outcome="EXCEPTION")
    parent=metric("parent","p",outcome="DEPENDENCY_FAILURE",groups=[group("different","c")])
    root=span("parent","p",outcome="dependency_rejection",children=["c"],failed=["c"])
    other=span("child","c","p",outcome="local_exception")
    assert not run(local,parent,trace(root,other))["confirmed"]


def test_single_registered_runtime_receipt_carries_original_reference():
    observed = metric("s","c",5,6,contract={"operator":"identity","operands":[5]})
    r = build_evidence_record(source_kind="runtime_diagnostics",source_id="ops.runtime",
                              target_service="s", observed_at=NOW,ingested_at=NOW,
                              payload=observed.payload,evidence_id="registered")
    assert run(r)["confirmed"]["s"][0]["supporting_evidence_ids"] == ["registered"]
    unknown = build_evidence_record(source_kind="runtime_diagnostics",source_id="unknown",
                                    target_service="s",observed_at=NOW,ingested_at=NOW,
                                    payload=observed.payload)
    assert not run(unknown)["confirmed"]


def test_incomplete_trace_cannot_erase_a_contradictory_local_outcome():
    m=metric("s","c",5,6,contract={"operator":"identity","operands":[5]})
    t=trace(span("parent","p",children=["c","missing"]),
            span("s","c","p",outcome="local_exception"))
    assert not run(m,t)["confirmed"]


def test_failed_child_has_no_ordinary_result_contract_confirmation():
    c=metric("s","c",5,6,contract={"operator":"identity","operands":[5]},
             groups=[group("child","fail")])
    assert not run(c)["confirmed"]
