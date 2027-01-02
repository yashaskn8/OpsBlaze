"""Exposed direct typed mechanism tests, including real disposable SQLite and queue operations."""
from datetime import UTC, datetime
import queue
import sqlite3
import time

import pytest

from backend.investigator.causal_engine import infer_request_origins
from backend.investigator.direct_fault_evidence import classify_pinned_local_measurement, typed_sqlite_failures
from backend.investigator.evidence_model import build_evidence_record

NOW=datetime(2026,12,1,13,tzinfo=UTC)


def receipt(kind,payload,service="local",source="instrument",eid=None):
    return build_evidence_record(source_kind=kind,target_service=service,source_id=source,
                                 payload=payload,observed_at=NOW,ingested_at=NOW,evidence_id=eid)


def compact_pg(**edits):
    payload={"stats_scope":"shared_cluster","reachable":True,"contended":True,
             "lock_waiting_queries":0,"ungranted_locks":0,"max_lock_wait_seconds":0.0,
             "connection_utilization":0.08}
    payload.update(edits)
    return receipt("postgresql_observation",payload)


def full_pg(**edits):
    payload={"stats_scope":"database_bound_plus_cluster_capacity","database_name":"named",
             "reachable":True,"contended":True,"lock_waiting_queries":0,"ungranted_locks":0,
             "shared_ungranted_locks":0,"max_lock_wait_seconds":0.0,
             "total_connections":5,"active_connections":3,"cluster_connections":90,
             "max_connections":100,"connection_utilization":0.05,"cluster_connection_utilization":0.9}
    payload.update(edits)
    return receipt("postgresql_observation",payload)


def test_cluster_connection_pressure_does_not_prove_named_db_lock():
    for c in (compact_pg(),full_pg()):
        v=classify_pinned_local_measurement(c)
        assert v.status=="UNSCOPED" and v.strength==0
    for c in (compact_pg(lock_waiting_queries=1),full_pg(ungranted_locks=2)):
        v=classify_pinned_local_measurement(c)
        assert v.status=="POSITIVE" and v.fault_class=="database_contention"


@pytest.mark.parametrize("r",[
    compact_pg(lock_waiting_queries=True),
    compact_pg(contended=False,lock_waiting_queries=1),
    compact_pg(max_lock_wait_seconds=-1),
    full_pg(connection_utilization=0.8),
    full_pg(total_connections=95),
    full_pg(lock_waiting_queries=6),
    full_pg(contended=False),
])
def test_malformed_or_contradictory_named_db_counters_are_invalid(r):
    assert classify_pinned_local_measurement(r).status=="INVALID"


def test_legacy_scope_does_not_change_historical_detector_behavior():
    assert classify_pinned_local_measurement(receipt("postgresql_observation",{"stats_scope":None,"contended":True})) is None
    assert classify_pinned_local_measurement(receipt("resource_queue_metrics",{"saturated":True})) is None


def actual_queue(occupied):
    q=queue.Queue(maxsize=1)
    if occupied:
        q.put_nowait("first")
    before=q.qsize()
    began=time.perf_counter_ns()
    blocked=int(q.full())
    failed=0
    try:
        q.put("request",timeout=.004)
    except queue.Full:
        failed=1
    elapsed=(time.perf_counter_ns()-began)/1e6
    return {"queue_capacity":q.maxsize,"queue_depth":before,"enqueue_attempt_count":1,
            "blocked_enqueue_count":blocked,"failed_enqueue_count":failed,
            "queue_wait_ms":elapsed,"saturated":bool(blocked)}


def test_actual_bounded_queue_failure_and_success():
    for occupied in (False,True):
        observed=actual_queue(occupied)
        claim=classify_pinned_local_measurement(receipt("resource_queue_metrics",observed))
        assert claim.status==("POSITIVE" if occupied else "NEGATIVE")
        assert claim.fault_class=="resource_pressure"


def q_payload(**edits):
    p={"queue_capacity":4,"queue_depth":4,"enqueue_attempt_count":3,"blocked_enqueue_count":2,
       "failed_enqueue_count":1,"queue_wait_ms":5,"saturated":True}
    p.update(edits)
    return receipt("resource_queue_metrics",p)


@pytest.mark.parametrize("r",[
    q_payload(failed_enqueue_count=3),
    q_payload(queue_depth=3),
    q_payload(queue_capacity=0),
    q_payload(queue_wait_ms=False),
    q_payload(queue_wait_ms=0),
    q_payload(saturated=False),
])
def test_queue_counters_and_full_wait_conflicts_invalid(r):
    assert classify_pinned_local_measurement(r).status=="INVALID"


def test_successful_recovered_enqueue_is_not_failed_resource_mechanism():
    assert classify_pinned_local_measurement(q_payload(failed_enqueue_count=0)).status=="UNSCOPED"


def metric_exception(code,*,engine="sqlite",service="storage",tid="db1",groups=(),eid=None):
    e={"trial_id":tid,"operation":"insert","outcome":"EXCEPTION","dependency_attempts":list(groups),
       "exception_type":"OperationalError","sqlite_errorcode":code,"database_engine":engine}
    return receipt("timeseries_metrics",{"functional_observations":[],"execution_observations":[e],
                                         "attempted_sample_count":1,"completed_sample_count":0,"contract_failures":0},
                   service,eid=eid)


def code_from_actual_locked_insert(path):
    a=sqlite3.connect(path,timeout=0)
    b=sqlite3.connect(path,timeout=0)
    try:
        a.execute("CREATE TABLE work (v INTEGER)")
        a.commit()
        a.execute("BEGIN IMMEDIATE")
        a.execute("INSERT INTO work VALUES (1)")
        try:
            b.execute("INSERT INTO work VALUES (2)")
        except sqlite3.OperationalError as e:
            return e.sqlite_errorcode
        raise AssertionError("Expected actual lock conflict")
    finally:
        a.rollback()
        a.close()
        b.close()


def typed(*rows):
    return typed_sqlite_failures(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))


def test_actual_sqlite_busy_specific_local_mechanism(tmp_path):
    code=code_from_actual_locked_insert(tmp_path/"disposable.sqlite")
    result=typed(metric_exception(code,eid="actual"))
    assert code==sqlite3.SQLITE_BUSY
    assert result["storage"][0]["fault_class"]=="database_contention"
    assert result["storage"][0]["supporting_evidence_ids"]==["actual"]


@pytest.mark.parametrize("code,engine",[(True,"sqlite"),(19,"sqlite"),(5,None),(5,"postgres"),(999,"sqlite")])
def test_sqlite_numeric_code_and_engine_binding_required(code,engine):
    assert not typed(metric_exception(code,engine=engine))


def test_observed_retry_success_cannot_promote_old_sqlite_attempt():
    bad=metric_exception(5,service="storage",tid="db1")
    parent={"trial_id":"req","operation":"request","outcome":"RETURNED","dependency_attempts":[{
        "call_id":"write","service":"storage","attempts":[{"span_id":"db1","outcome":"FAILED"},{"span_id":"db2","outcome":"RETURNED"}]
    }]}
    observed=receipt("timeseries_metrics",{"attempted_sample_count":1,"completed_sample_count":1,
                                            "contract_failures":0,"functional_observations":[
        {"trial_id":"req","operation":"request","expected":1,"actual":1}
    ],"execution_observations":[parent]},service="caller")
    assert not typed(bad,observed)


def test_propagated_failed_child_does_not_prove_sqlite_error_origin():
    child={"call_id":"invoke","service":"other","attempts":[{"span_id":"remote","outcome":"FAILED"}]}
    assert not typed(metric_exception(5,groups=[child]))
