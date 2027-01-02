"""Control the owner-written local workloads; no production inference claims."""

import asyncio
import sqlite3

import pytest

from scripts.titan_detection_workload import capture_case, plan


def _acquire(name):
    p = plan()
    case = next(c for c in p["cases"] if c[0] == name)
    return asyncio.run(capture_case(*case[:4], p))


def _metrics(case):
    return {
        r["target"]: r["payload"]
        for r in case["records"]
        if r["kind"] == "timeseries_metrics"
    }


def _spans(case):
    return [
        s
        for r in case["records"]
        if r["kind"] == "distributed_traces"
        for s in r["payload"]["spans"]
    ]


def test_sqlite_failure_is_actual_sqlite_busy_exception():
    c = _acquire("shared_db_lock")
    metrics = _metrics(c)
    assert c["request_spans"] == 18
    trials = metrics["vault"]["execution_observations"]
    assert len(trials) == 6
    assert all(
        t["outcome"] == "EXCEPTION" and t["sqlite_errorcode"] == sqlite3.SQLITE_BUSY
        for t in trials
    )
    assert all(
        t["outcome"] == "DEPENDENCY_FAILURE"
        for t in metrics["portal"]["execution_observations"]
    )


def test_real_queue_full_deadline_not_database_or_caller_error():
    m = _metrics(_acquire("queue_capacity_timeout"))
    assert all(
        t["exception_type"] == "TimeoutError"
        for t in m["quota"]["execution_observations"]
    )
    assert all(
        t["outcome"] == "RETURNED" for t in m["orders"]["execution_observations"]
    )
    assert all(
        t["outcome"] == "DEPENDENCY_FAILURE"
        for t in m["shipping"]["execution_observations"]
    )


def test_wrong_vault_value_is_not_introduced_by_healthy_transformers():
    m = _metrics(_acquire("shared_wrong_data"))
    assert m["vault"]["contract_failures"] == 6
    assert (
        m["portal"]["contract_failures"]
        == m["shipping"]["contract_failures"]
        == m["orders"]["contract_failures"]
        == 0
    )
    for service in m:
        for trial in m[service]["functional_observations"]:
            assert sum(trial["equality_contract"]["operands"]) == trial["expected"]


@pytest.mark.parametrize(
    "name",
    [
        "vault_trace_missing_probe_retained",
        "shipping_probe_missing_trace_retained",
        "vault_all_telemetry_missing",
    ],
)
def test_missing_source_distinctions(name):
    c = _acquire(name)
    m = _metrics(c)
    spans = _spans(c)
    svc = name.split("_", 1)[0]
    visible_span_services = {s["service"] for s in spans}
    if name == "vault_trace_missing_probe_retained":
        assert svc in m and svc not in visible_span_services
    elif name == "shipping_probe_missing_trace_retained":
        assert svc not in m and svc in visible_span_services
    else:
        assert svc not in m and svc not in visible_span_services


def test_fanout_worker_has_two_actual_local_children_and_shared_leaf_called_twice():
    c = _acquire("healthy")
    spans = _spans(c)
    by_id = {s["span_id"]: s for s in spans}
    portal = [s for s in spans if s["service"] == "portal"]
    assert len(portal) == 3
    for s in portal:
        assert {by_id[c]["service"] for c in s["child_span_ids"]} == {
            "orders",
            "shipping",
        }
    assert len([s for s in spans if s["service"] == "vault"]) == 6
    # Evidence contains neither interventions nor expected detection site labels.
    assert all("truth" not in r and "interventions" not in r for r in c["records"])
