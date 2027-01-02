"""Actual disposable native engine capacity failures, not generic log labels."""
from contextlib import closing
from datetime import UTC, datetime
import sqlite3

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence, infer_request_origins
from backend.investigator.direct_fault_evidence import typed_sqlite_failures
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026,12,1,13,tzinfo=UTC)


def record(kind,service,payload,eid):
    return build_evidence_record(source_kind=kind,target_service=service,source_id="local-native-instrument",
        payload=payload,evidence_id=eid,observed_at=NOW,ingested_at=NOW)


def actual_page_budget(path, constrained, *, retry=False):
    """Limit a tiny disposable database, never fill the host filesystem."""
    with closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA page_size=512")
        c.execute("CREATE TABLE artifacts(payload BLOB NOT NULL)")
        c.commit()
        pages=c.execute("PRAGMA page_count").fetchone()[0]
        limit=pages if constrained else pages+20
        assert c.execute(f"PRAGMA max_page_count={limit}").fetchone()[0] == limit
        try:
            c.execute("INSERT INTO artifacts VALUES (?)",(b"z"*2048,))
            c.commit()
            return None
        except sqlite3.OperationalError as exc:
            observed = type(exc).__name__,exc.sqlite_errorcode
            if retry:
                c.rollback()
                assert c.execute(f"PRAGMA max_page_count={pages+20}").fetchone()[0]==pages+20
                c.execute("INSERT INTO artifacts VALUES (?)",(b"z"*2048,))
                c.commit()
                assert c.execute("SELECT length(payload) FROM artifacts").fetchall()==[(2048,)]
            return observed


def terminal_error(err,service="store",tid="native-put"):
    exc,code=err
    return record("timeseries_metrics",service,{
        "attempted_sample_count":1,"completed_sample_count":0,"contract_failures":0,
        "functional_observations":[],
        "execution_observations":[{"trial_id":tid,"operation":"insert_artifact","outcome":"EXCEPTION",
            "dependency_attempts":[],"exception_type":exc,"database_engine":"sqlite","sqlite_errorcode":code}],
    },"engine")


def findings(*rows):
    return typed_sqlite_failures(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))


def test_actual_sqlite_page_budget_failure_detects_scoped_local_resource(tmp_path):
    err=actual_page_budget(tmp_path/"tiny.sqlite",True)
    assert err == ("OperationalError",sqlite3.SQLITE_FULL)
    r=terminal_error(err)
    witness=findings(r)["store"]
    assert len(witness)==1 and witness[0]["fault_class"]=="resource_pressure"
    assert witness[0]["mechanism"]=="observed_sqlite_capacity_result"
    assert witness[0]["scope"]=="observed_local_database_operation"
    assert witness[0]["supporting_evidence_ids"]==["engine"]
    health=record("service_health","store",{"status_code":503,"healthy":False},"health")
    out=analyze_operational_evidence([r,health],now=NOW)
    assert [(x["service"],x["fault_class"]) for x in out.root_causes]==[("store","resource_pressure")]
    assert out.evidence_summary["root_set_complete"] is False
    assert not out.recommendations


def test_clean_page_budget_completes_the_same_operation(tmp_path):
    assert actual_page_budget(tmp_path/"room.sqlite",False) is None
    ok=record("timeseries_metrics","store",{
        "attempted_sample_count":1,"completed_sample_count":1,"contract_failures":0,
        "functional_observations":[{"trial_id":"write","operation":"insert_artifact","expected":1,"actual":1}],
        "execution_observations":[{"trial_id":"write","operation":"insert_artifact","outcome":"RETURNED","dependency_attempts":[]}],
    },"done")
    assert not findings(ok)


def test_actual_enforced_constraint_does_not_certify_storage_pressure(tmp_path):
    with closing(sqlite3.connect(tmp_path/"guard.sqlite")) as c:
        c.execute("CREATE TABLE limits (v INTEGER CHECK(v>=0))")
        with pytest.raises(sqlite3.IntegrityError) as e:
            c.execute("INSERT INTO limits VALUES (-1)")
    r=terminal_error((type(e.value).__name__,e.value.sqlite_errorcode))
    assert e.value.sqlite_errorcode & 255 == sqlite3.SQLITE_CONSTRAINT
    assert not findings(r)


def test_successful_actual_retry_does_not_refer_terminal_old_capacity_attempt(tmp_path):
    err=actual_page_budget(tmp_path/"limited.sqlite",True,retry=True)
    r=terminal_error(err)
    # The same actual database write succeeded after its disposable page
    # budget was increased. No production storage settings were changed.
    parent=record("timeseries_metrics","caller",{
        "attempted_sample_count":1,"completed_sample_count":1,"contract_failures":0,
        "functional_observations":[{"trial_id":"parent","operation":"artifact_request","expected":1,"actual":1}],
        "execution_observations":[{"trial_id":"parent","operation":"artifact_request","outcome":"RETURNED",
            "dependency_attempts":[{"call_id":"retry","service":"store","attempts":[
                {"span_id":"native-put","outcome":"FAILED"},{"span_id":"retry-put","outcome":"RETURNED"}]}]}],
    },"parent-evidence")
    assert not findings(r,parent)


def test_contradictory_same_trial_trace_withholds_actual_capacity_error(tmp_path):
    err=actual_page_budget(tmp_path/"limited.sqlite",True)
    r=terminal_error(err)
    trace=record("distributed_traces","store",{"spans":[{
        "trace_id":"request","span_id":"native-put","parent_span_id":None,"service":"store",
        "started_ns":0,"ended_ns":100,"status_code":200,"outcome":"success",
        "child_span_ids":[],"failed_dependency_span_ids":[],"contract_violations":0,
    }]},"contradiction")
    assert not findings(r,trace)


@pytest.mark.parametrize("err", [("OperationalError",8),("OperationalError",18),("IntegrityError",13),("OperationalError",True)])
def test_other_engine_rejections_or_wrong_exception_type_not_capacity_proof(err):
    assert not findings(terminal_error(err))



def test_actual_readonly_policy_rejection_does_not_certify_resource_failure(tmp_path):
    path=tmp_path/"guard.sqlite"
    with closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE values_observed(v INTEGER)")
        c.commit()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as c:
        with pytest.raises(sqlite3.OperationalError) as e:
            c.execute("INSERT INTO values_observed VALUES (1)")
    assert e.value.sqlite_errorcode & 255 == sqlite3.SQLITE_READONLY
    assert not findings(terminal_error((type(e.value).__name__,e.value.sqlite_errorcode)))
