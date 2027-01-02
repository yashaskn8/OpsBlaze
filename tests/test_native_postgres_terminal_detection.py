"""Actual disposable native PostgreSQL operation failures and exact terminal proof guards."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from urllib.parse import urlsplit

import asyncpg
import pytest

from backend.investigator.causal_engine import analyze_operational_evidence, infer_request_origins
from backend.investigator.evidence_model import build_evidence_record
from backend.settings import get_settings

NOW=datetime(2026,12,1,13,tzinfo=UTC)


def metric(event, *, service="store", tid="tx", groups=None):
    state,exc=event
    execution={"trial_id":tid,"operation":"local-transaction","outcome":"EXCEPTION",
               "exception_type":exc,"database_engine":"postgres","sqlstate":state,"dependency_attempts":groups or []}
    return build_evidence_record(source_kind="timeseries_metrics",source_id="observed-pg-operation",target_service=service,
        payload={"attempted_sample_count":1,"completed_sample_count":0,"contract_failures":0,
                 "functional_observations":[],"execution_observations":[execution]},
        evidence_id="terminal",observed_at=NOW,ingested_at=NOW)


def healthy():
    return build_evidence_record(source_kind="service_health",source_id="liveness",target_service="store",
            payload={"status_code":200,"healthy":True},evidence_id="health",observed_at=NOW,ingested_at=NOW)


async def observe(conn, sql):
    try:
        await conn.execute(sql)
    except asyncpg.PostgresError as exc:
        return exc.sqlstate,type(exc).__name__
    return None


async def native_events(dsn):
    """Run only against a new local database allocated by the isolated fixture."""
    parsed=urlsplit(dsn)
    assert parsed.hostname=="127.0.0.1" and parsed.path.startswith("/case_")
    a=await asyncpg.connect(dsn=dsn)
    b=await asyncpg.connect(dsn=dsn)
    try:
        await a.execute("CREATE TABLE scoped_terminal (id integer PRIMARY KEY, v integer CHECK(v>=0))")
        await a.execute("INSERT INTO scoped_terminal VALUES (1,1),(2,1)")
        # A real conflicting lock, followed by actual successful retry.
        tx=a.transaction()
        await tx.start()
        try:
            await a.execute("UPDATE scoped_terminal SET v=v+1 WHERE id=1")
            lock=await observe(b,"SELECT * FROM scoped_terminal WHERE id=1 FOR UPDATE NOWAIT")
        finally:
            await tx.rollback()
        retry=await observe(b,"SELECT * FROM scoped_terminal WHERE id=1 FOR UPDATE NOWAIT")
        # A real serialization conflict under a previous read snapshot.
        ta=a.transaction(isolation="serializable")
        tb=b.transaction(isolation="serializable")
        await ta.start()
        await tb.start()
        try:
            await a.fetchval("SELECT v FROM scoped_terminal WHERE id=1")
            await b.fetchval("SELECT v FROM scoped_terminal WHERE id=1")
            await a.execute("UPDATE scoped_terminal SET v=v+1 WHERE id=1")
            await ta.commit()
            serial=await observe(b,"UPDATE scoped_terminal SET v=v+1 WHERE id=1")
        finally:
            await tb.rollback()
        # A real deadlock, not a timeout or a simulated error label.
        ta=a.transaction()
        tb=b.transaction()
        await ta.start()
        await tb.start()
        await a.execute("UPDATE scoped_terminal SET v=v+1 WHERE id=1")
        await b.execute("UPDATE scoped_terminal SET v=v+1 WHERE id=2")

        async def cross(conn,transaction,sql):
            try:
                return await observe(conn,sql)
            finally:
                await transaction.rollback()

        deadlock=await asyncio.wait_for(asyncio.gather(
            cross(a,ta,"UPDATE scoped_terminal SET v=v+1 WHERE id=2"),
            cross(b,tb,"UPDATE scoped_terminal SET v=v+1 WHERE id=1"),
        ),timeout=8)
        # Actual negative controls: query cancellation and expected constraint
        # enforcement are not evidence of a database concurrency mechanism.
        await b.execute("SET statement_timeout='20ms'")
        try:
            canceled=await observe(b,"SELECT pg_sleep(0.1)")
        finally:
            await b.execute("RESET statement_timeout")
        unique=await observe(b,"INSERT INTO scoped_terminal VALUES (1,9)")
        check=await observe(b,"INSERT INTO scoped_terminal VALUES (3,-1)")
        assert retry is None
        return {"lock":lock,"serial":serial,"deadlock":next(x for x in deadlock if x is not None),
                "canceled":canceled,"unique":unique,"check":check},retry,deadlock
    finally:
        await asyncio.gather(a.close(),b.close())


def findings(*rows):
    from backend.investigator.direct_fault_evidence import typed_postgresql_failures
    return typed_postgresql_failures(rows,rows,now=NOW,request_origins=infer_request_origins(rows,rows,now=NOW))


@pytest.mark.integration
@pytest.mark.pg_e2e
@pytest.mark.asyncio
async def test_real_native_transaction_terminal_mechanisms(fresh_pg_database):
    # Explicit fixture always provisions a fresh loopback-owned database.
    dsn=get_settings().database_url.replace("postgresql+asyncpg://","postgresql://",1)
    events,retry,deadlocks=await native_events(dsn)
    assert events["lock"]==("55P03","LockNotAvailableError")
    assert events["serial"]==("40001","SerializationError")
    assert events["deadlock"]==("40P01","DeadlockDetectedError")
    assert deadlocks.count(None)==1 and retry is None
    assert [events[k][0] for k in ("canceled","unique","check")]==["57014","23505","23514"]
    for name in ("lock","serial","deadlock"):
        row=metric(events[name])
        report=analyze_operational_evidence([row,healthy()],now=NOW)
        assert [(x["service"],x["fault_class"]) for x in report.root_causes]==[("store","database_contention")]
        assert report.evidence_summary["root_set_complete"] is False
        assert not report.recommendations
        witness=findings(row)["store"][0]
        assert witness["sqlstate"]==events[name][0]
        assert witness["scope"]=="observed_local_database_operation"
    for name in ("canceled","unique","check"):
        assert not findings(metric(events[name]))
    # The real lock attempt above successfully retried after release; a
    # grouped observation of that actual success is not the old incident root.
    parent=build_evidence_record(source_kind="timeseries_metrics",source_id="observed-caller",target_service="caller",
        payload={"attempted_sample_count":1,"completed_sample_count":1,"contract_failures":0,
                 "functional_observations":[{"trial_id":"parent","operation":"request","expected":1,"actual":1}],
                 "execution_observations":[{"trial_id":"parent","operation":"request","outcome":"RETURNED",
                     "dependency_attempts":[{"call_id":"actual-call","service":"store","attempts":[
                      {"span_id":"tx","outcome":"FAILED"},{"span_id":"retry","outcome":"RETURNED"}]}]}]},
        evidence_id="retry-parent",observed_at=NOW,ingested_at=NOW)
    assert not findings(metric(events["lock"]),parent)
    mixed=aggregate(metric(events["lock"]),returned(retry is None,tid="retry"),eid="actual-mixed-lock-retry")
    assert not findings(mixed)
    # Acquiring the actual parent retry receipt cannot authorize the old attempt either.
    assert not findings(mixed,parent)


@pytest.mark.parametrize("bad",[
    ("55P03","SerializationError"),("40001","LockNotAvailableError"),
    ("40P01","OperationalError"),("57014","QueryCanceledError"),("23505","UniqueViolationError"),
    ("55p03","LockNotAvailableError"),(55003,"LockNotAvailableError"),
])
def test_bad_or_unclassified_terminal_pairs_never_become_native_proof(bad):
    assert not findings(metric(bad))


def trace(service,outcome):
    return build_evidence_record(source_kind="distributed_traces",source_id="request-trace",target_service=service,
        payload={"spans":[{"trace_id":"call","span_id":"tx","parent_span_id":None,"service":service,
                           "started_ns":0,"ended_ns":100,"status_code":200 if outcome=="success" else 503,
                           "outcome":outcome,"child_span_ids":[],"failed_dependency_span_ids":[],"contract_violations":0}]},
        evidence_id="trace",observed_at=NOW,ingested_at=NOW)


def test_wrong_owner_trace_is_not_borrowed_and_same_scope_contradiction_vetoes():
    row=metric(("55P03","LockNotAvailableError"))
    unrelated=findings(row,trace("other","local_exception"))
    assert unrelated["store"][0]["supporting_evidence_ids"]==["terminal"]
    assert not findings(row,trace("store","success"))
    ok=findings(row,trace("store","local_exception"))
    assert ok["store"][0]["supporting_evidence_ids"]==["terminal","trace"]


def test_propagated_dependency_failure_never_becomes_postgres_terminal_origin():
    row=metric(("55P03","LockNotAvailableError"),groups=[
        {"call_id":"remote","service":"other","attempts":[{"span_id":"other-span","outcome":"FAILED"}]},
    ])
    assert not findings(row)


def returned(completed=True, service="store", operation="local-transaction", eid="returned", tid="completed"):
    return build_evidence_record(source_kind="timeseries_metrics",source_id="observed-pg-return",target_service=service,
        payload={"attempted_sample_count":1,"completed_sample_count":1,"contract_failures":int(not completed),
                 "functional_observations":[{"trial_id":tid,"operation":operation,"expected":True,"actual":completed}],
                 "execution_observations":[{"trial_id":tid,"operation":operation,"outcome":"RETURNED",
                     "dependency_attempts":[],"database_engine":"postgres"}]},
        evidence_id=eid,observed_at=NOW,ingested_at=NOW)


def aggregate(failed,completed,eid="mixed"):
    a,b=failed.payload,completed.payload
    return build_evidence_record(source_kind="timeseries_metrics",source_id="measured-pg-aggregate",target_service="store",
        payload={"attempted_sample_count":2,"completed_sample_count":1,
                 "contract_failures":b["contract_failures"],"functional_observations":b["functional_observations"],
                 "execution_observations":a["execution_observations"]+b["execution_observations"]},
        evidence_id=eid,observed_at=NOW,ingested_at=NOW)


def test_mixed_same_operation_aggregate_requires_actual_final_failed_lineage():
    bad=metric(("55P03","LockNotAvailableError"))
    clean=returned()
    mixed=aggregate(bad,clean)
    assert not findings(mixed)
    # An actual root request failure is independently identified as terminal.
    precise=findings(mixed,trace("store","local_exception"))
    assert precise["store"][0]["supporting_evidence_ids"]==["mixed","trace"]


def test_same_operation_separate_receipt_and_other_operation_not_retry_inference():
    bad=metric(("55P03","LockNotAvailableError"))
    assert findings(bad,returned())["store"][0]["supporting_evidence_ids"]==["terminal"]
    assert findings(aggregate(bad,returned(operation="different")))["store"][0]["supporting_evidence_ids"]==["mixed"]
