import sqlite3

from scripts.titan_wire_workload import acquire_case, plan


def _case(name):
    p = plan()
    c = next(r for r in p["cases"] if r[0] == name)
    return acquire_case(*c[:4], p)


def _find(c, kind, service):
    return next(r for r in c["records"] if r["kind"] == kind and r["target"] == service)


def _spans(c):
    return {
        s["span_id"]: s
        for r in c["records"]
        if r["kind"] == "distributed_traces"
        for s in r["payload"]["spans"]
    }


def test_native_sqlite_lock_is_actual_busy_error_and_elapsed_write():
    c = _case("native_write_lock")
    assert c["request_spans"] == 15
    db = _find(c, "runtime_diagnostics", "storage")["payload"]
    assert db["sqlite_errorcodes"] == [sqlite3.SQLITE_BUSY] * 3
    assert db["database_wait_ms"] > 0
    actual = _find(c, "timeseries_metrics", "storage")["payload"][
        "execution_observations"
    ]
    assert all(
        r["exception_type"] == "OperationalError"
        and r["sqlite_errorcode"] == sqlite3.SQLITE_BUSY
        and r["database_engine"] == "sqlite"
        for r in actual
    )


def test_actual_bounded_enqueue_timeout_records_capacity():
    c = _case("actual_queue_capacity")
    q = _find(c, "resource_queue_metrics", "mail_queue")["payload"]
    assert q["queue_depth"] == q["queue_capacity"] == 1
    assert (
        q["failed_enqueue_count"]
        == q["blocked_enqueue_count"]
        == q["enqueue_attempt_count"]
        == 3
    )
    assert q["queue_wait_ms"] > 0 and q["saturated"] is True


def test_actual_wire_wrapper_rejects_wrong_completed_inner_operation():
    c = _case("pricing_wrong_rejected")
    spans = _spans(c)
    metric = _find(c, "timeseries_metrics", "pricing")["payload"]
    assert metric["completed_sample_count"] == metric["contract_failures"] == 3
    for row in metric["functional_observations"]:
        binding = row["enclosing_span"]
        wrapper = spans[binding["span_id"]]
        assert row["trial_id"] != wrapper["span_id"]
        assert wrapper["outcome"] == "other_failure" and wrapper["status_code"] == 503
        assert (
            wrapper["started_ns"]
            <= binding["started_ns"]
            <= binding["ended_ns"]
            <= wrapper["ended_ns"]
        )


def test_wrong_db_value_propagates_through_correct_math():
    c = _case("storage_wrong_value_propagates")
    assert (
        _find(c, "timeseries_metrics", "storage")["payload"]["contract_failures"] == 3
    )
    assert all(
        _find(c, "timeseries_metrics", s)["payload"]["contract_failures"] == 0
        for s in ("pricing", "dispatch", "settle")
    )


def test_missing_queue_source_does_not_create_positive_healthy_observation():
    c = _case("queue_all_local_sources_missing")
    assert "mail_queue" not in {s["service"] for s in _spans(c).values()}
    assert _find(c, "resource_queue_metrics", "mail_queue")["availability"] == "MISSING"


def test_sensor_caps_are_frozen_and_no_required_profile():
    p = plan()
    assert "required_probes" not in p
    for k in ("fixed_trace", "fixed_resource"):
        assert len(p[k]) <= p["adaptive_budget"]["max_probes"]
        assert (
            sum(p["authorized_probes"][v] for v in p[k])
            <= p["adaptive_budget"]["max_cost_units"]
        )
