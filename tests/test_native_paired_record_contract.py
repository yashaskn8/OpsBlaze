"""Actual owned SQLite paired-row transformations and bounded exact replay guards."""
from contextlib import closing
from datetime import UTC, datetime
import random
import sqlite3

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.direct_fault_evidence import replay_integer_contract, verified_current_trials
from backend.investigator.evidence_model import build_evidence_record

NOW=datetime(2026,12,1,13,tzinfo=UTC)


def native_total(pairs,wrong):
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE measured (ordinal INTEGER PRIMARY KEY, quantity INTEGER NOT NULL, price INTEGER NOT NULL)")
        c.executemany("INSERT INTO measured VALUES (?,?,?)",
                      [(i,q,p) for i,(q,p) in enumerate(pairs)])
        observed=c.execute("SELECT quantity,price FROM measured ORDER BY ordinal").fetchall()
        if wrong:
            result=c.execute(
                "SELECT SUM(a.quantity*b.price) FROM measured a JOIN measured b "
                "ON b.ordinal=(SELECT MAX(ordinal) FROM measured)-a.ordinal"
            ).fetchone()[0]
        else:
            result=c.execute("SELECT SUM(quantity*price) FROM measured").fetchone()[0]
    return [v for pair in observed for v in pair],sum(q*p for q,p in observed),result


def metric(operands,expected,actual):
    return build_evidence_record(source_kind="timeseries_metrics",target_service="settlement",
             source_id="owned-metrics",evidence_id="paired-return",observed_at=NOW,ingested_at=NOW,
             payload={"attempted_sample_count":1,"completed_sample_count":1,"contract_failures":int(expected!=actual),
                 "functional_observations":[{"trial_id":"checked-pairs","operation":"weighted-total",
                    "expected":expected,"actual":actual,
                    "equality_contract":{"operator":"dot_product","operands":operands}}],
                 "execution_observations":[{"trial_id":"checked-pairs","operation":"weighted-total",
                    "outcome":"RETURNED","dependency_attempts":[]}]})


def health():
    return build_evidence_record(source_kind="service_health",target_service="settlement",
             source_id="liveness",evidence_id="health",observed_at=NOW,ingested_at=NOW,
             payload={"status_code":200,"healthy":True})


@pytest.mark.parametrize("pairs",[
    [(4,11),(2,7),(6,3)], [(3,19),(-5,2),(7,2),(4,6)], [(0,11),(3,8)],
])
@pytest.mark.parametrize("wrong",[True,False])
def test_actual_native_paired_result_despite_green_liveness(pairs,wrong):
    operands,expected,actual=native_total(pairs,wrong)
    assert (actual!=expected)==wrong
    row=metric(operands,expected,actual)
    rows=[row,health()]
    verified=verified_current_trials(rows,rows,now=NOW,request_origins=None)
    assert set(verified)=={("settlement","checked-pairs")}
    assert verified[("settlement","checked-pairs")][0].arithmetic_violation is wrong
    report=analyze_operational_evidence(rows,now=NOW)
    assert not report.recommendations
    if wrong:
        assert [(r["service"],r["fault_class"]) for r in report.root_causes]==[("settlement","application_failure")]
        assert report.evidence_summary["root_set_complete"] is False
    else:
        assert report.decision=="NO_FAULT_CONFIRMED" and not report.root_causes


def test_paired_integer_total_differential_against_actual_sqlite():
    rng=random.Random(11194)
    for _ in range(80):
        pairs=[(rng.randrange(-1_000_000,1_000_000),rng.randrange(-1_000_000,1_000_000))
               for _ in range(rng.randint(1,8))]
        operands,expected,actual=native_total(pairs,False)
        assert type(actual) is int and actual==expected
        assert replay_integer_contract({"operator":"dot_product","operands":operands})==actual


@pytest.mark.parametrize("operands",[
    [],[1],[1,2,3],list(range(18)),[True,1],[3.0,5],[2**63,0],[2**62,3],
    [2**63-1,1,1,1,-1,1],[-2**63,1,-1,1,1,1],
])
def test_malformed_or_intermediate_overflow_does_not_certify(operands):
    assert replay_integer_contract({"operator":"dot_product","operands":operands}) is None


def test_actual_pairs_not_marginal_totals_or_float_coercion():
    q=[2**53+1,1,2**53,-1]
    assert replay_integer_contract({"operator":"dot_product","operands":q})==1
    actual_rows,correct,wrong=native_total([(4,11),(2,7),(6,3)],True)
    # Caller-supplied expected equal to the wrong native result cannot meet
    # the independently replayed arithmetic requirement.
    bad=metric(actual_rows,wrong,wrong)
    assert not verified_current_trials([bad],[bad],now=NOW,request_origins=None)
