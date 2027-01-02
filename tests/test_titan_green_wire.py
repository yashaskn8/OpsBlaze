import sqlite3

from scripts.titan_green_wire import acquire_case, plan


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


def test_green_liveness_does_not_hide_actual_failed_queue_operation():
    c = _case("green_actual_enqueue_failure")
    assert c["request_spans"] == 21 and c["actual_liveness_requests"] == 6
    assert all(
        r["payload"]["status_code"] == 200 and r["payload"]["healthy"] is True
        for r in c["records"]
        if r["kind"] == "service_health"
    )
    spans = _spans(c)
    assert all(
        s["status_code"] == 503 and s["outcome"] == "local_exception"
        for s in spans.values()
        if s["service"] == "mail_queue"
    )
    queue = _find(c, "resource_queue_metrics", "mail_queue")["payload"]
    assert queue["failed_enqueue_count"] == queue["blocked_enqueue_count"] == 3


def test_genuine_shared_wal_lock_measured_at_one_service():
    c = _case("green_shared_native_lock")
    spans = _spans(c)
    roots = [s for s in spans.values() if s["service"] == "storage"]
    assert len(roots) == 6
    assert {spans[s["parent_span_id"]]["service"] for s in roots} == {
        "pricing",
        "audit",
    }
    assert all(s["outcome"] == "local_exception" for s in roots)
    db = _find(c, "runtime_diagnostics", "storage")["payload"]
    assert db["sqlite_errorcodes"] == [sqlite3.SQLITE_BUSY] * 6


def test_propagated_wrong_shared_value_not_local_arithmetic_mismatch():
    c = _case("green_wrong_storage_value")
    assert (
        _find(c, "timeseries_metrics", "storage")["payload"]["contract_failures"] == 6
    )
    assert all(
        _find(c, "timeseries_metrics", s)["payload"]["contract_failures"] == 0
        for s in ("pricing", "audit", "settle")
    )


def test_no_trace_authorization_is_predeclared_not_fault_label():
    c = _case("typed_queue_no_trace_authorization")
    assert "distributed_traces" not in c["available_probe_kinds"]
    assert (
        _find(c, "resource_queue_metrics", "mail_queue")["payload"][
            "failed_enqueue_count"
        ]
        == 3
    )
    assert "truth" not in c and "interventions" not in c


def test_fixed_sets_share_cap_and_default_profile_is_absent():
    p = plan()
    assert "required_probes" not in p
    for k in ("fixed_trace", "fixed_resource", "fixed_typed"):
        assert len(p[k]) <= p["adaptive_budget"]["max_probes"]
        assert (
            sum(p["authorized_probes"][name] for name in p[k])
            <= p["adaptive_budget"]["max_cost_units"]
        )
