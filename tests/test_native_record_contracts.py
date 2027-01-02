"""Actual benign record/quotient transformations, not inferred or benchmark-specific claims."""
from contextlib import closing
from datetime import UTC, datetime
import random
import sqlite3

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.direct_fault_evidence import replay_integer_contract, verified_current_trials
from backend.investigator.evidence_model import build_evidence_record

NOW=datetime(2026,12,1,13,tzinfo=UTC)
DATA=[9,-4,9,3]


def query_aggregate(operator,wrong):
    expected_fn={"minimum":min,"maximum":max,"distinct_count":lambda xs:len(set(xs))}
    correct_sql={"minimum":"MIN(x)", "maximum":"MAX(x)","distinct_count":"COUNT(DISTINCT x)"}
    incorrect_sql={"minimum":"MAX(x)","maximum":"MIN(x)","distinct_count":"COUNT(*)"}
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE measured (ordinal INTEGER PRIMARY KEY,x INTEGER NOT NULL)")
        c.executemany("INSERT INTO measured VALUES (?,?)",enumerate(DATA))
        operands=[row[0] for row in c.execute("SELECT x FROM measured ORDER BY ordinal")]
        expr=(incorrect_sql if wrong else correct_sql)[operator]
        actual=c.execute("SELECT "+expr+" FROM measured").fetchone()[0]
    return operands,expected_fn[operator](operands),actual


def signed_transform(operator,wrong):
    operands=[-17,5]
    with closing(sqlite3.connect(":memory:")) as c:
        quotient,rem=c.execute("SELECT ? / ?, ? % ?",[*operands,*operands]).fetchone()
    a,b=operands
    if operator=="quotient_trunc":
        return operands,quotient,a//b if wrong else quotient
    return operands,rem,a%b if wrong else rem


def metric(operator, operands, expected, actual):
    returned={"trial_id":"operation","operation":"measured_records",
              "expected":expected,"actual":actual,
              "equality_contract":{"operator":operator,"operands":operands}}
    execution={"trial_id":"operation","operation":"measured_records","outcome":"RETURNED",
               "dependency_attempts":[]}
    return build_evidence_record(source_kind="timeseries_metrics",target_service="calculator",
              source_id="owner-instrument",evidence_id="measured",observed_at=NOW,ingested_at=NOW,
              payload={"attempted_sample_count":1,"completed_sample_count":1,
                  "contract_failures":int(expected!=actual),
                  "functional_observations":[returned],"execution_observations":[execution]})


def health():
    return build_evidence_record(source_kind="service_health",target_service="calculator",
              source_id="health",evidence_id="health",observed_at=NOW,ingested_at=NOW,
              payload={"status_code":200,"healthy":True})


OPS=("minimum","maximum","distinct_count","quotient_trunc","remainder_trunc")


@pytest.mark.parametrize("operator",OPS)
@pytest.mark.parametrize("wrong",[False,True])
def test_real_record_and_signed_transform_detected_or_verified_clean(operator,wrong):
    inputs=(query_aggregate if operator in OPS[:3] else signed_transform)(operator,wrong)
    operands, expected, actual=inputs
    assert (expected!=actual)==wrong
    row=metric(operator,operands,expected,actual)
    rows=[row,health()]
    # Actual completed operation is independently checked even when liveness
    # remains green. No arbitrary root-set completeness or recovery follows.
    verified=verified_current_trials(rows,rows,now=NOW,request_origins=None)
    assert set(verified)=={("calculator","operation")}
    assert verified[("calculator","operation")][0].arithmetic_violation is wrong
    out=analyze_operational_evidence(rows,now=NOW)
    assert not out.recommendations
    if wrong:
        assert [(x["service"],x["fault_class"]) for x in out.root_causes]==[("calculator","application_failure")]
        assert out.evidence_summary["root_set_complete"] is False
    else:
        assert out.decision=="NO_FAULT_CONFIRMED" and not out.root_causes


@pytest.mark.parametrize("operator",["quotient_trunc","remainder_trunc"])
def test_signed_boundary_differential_against_real_sqlite_engine(operator):
    rng=random.Random(8122)
    pairs=[(-2**63,1),(-2**63,3),(2**63-1,-7),(2**53+1,1),(-2**53-1,-1),(-5,2),(5,-2)]
    pairs.extend((rng.randint(-2**63,2**63-1), rng.randint(-10000,10000) or 1) for _ in range(96))
    query="SELECT ? / ?" if operator=="quotient_trunc" else "SELECT ? % ?"
    with closing(sqlite3.connect(":memory:")) as c:
        for a,b in pairs:
            oracle=c.execute(query,(a,b)).fetchone()[0]
            assert type(oracle) is int
            assert replay_integer_contract({"operator":operator,"operands":[a,b]})==oracle


@pytest.mark.parametrize("operator,operands",[
    ("minimum",[]),("maximum",[True,3]),("distinct_count",[1,1.0]),("minimum",[None]),
    ("maximum",[2**63]),("distinct_count",list(range(17))),("quotient_trunc",[1,0]),
    ("remainder_trunc",[1,0]),("quotient_trunc",[-2**63,-1]),("remainder_trunc",[-2**63,-1]),
    ("quotient_trunc",[1]),("remainder_trunc",[-7,3,9]),("floor_div",[1,2]),
])
def test_invalid_domain_never_becomes_verified_contract(operator,operands):
    assert replay_integer_contract({"operator":operator,"operands":operands}) is None


def test_distinct_large_ints_stay_distinct_and_untrusted_expected_not_authoritative():
    values=[2**53,2**53+1,2**53]
    assert replay_integer_contract({"operator":"distinct_count","operands":values})==2
    row=metric("minimum",[9,4],9,4)
    rows=[row,health()]
    assert not verified_current_trials(rows,rows,now=NOW,request_origins=None)
    assert not analyze_operational_evidence(rows,now=NOW).root_causes
