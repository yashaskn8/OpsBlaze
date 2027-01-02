import sqlite3

import pytest

from scripts.titan_roster_wire import acquire_case, fixed_scope_check, plan


def _case(name):
    spec = plan()
    row = next(r for r in spec["cases"] if r[0] == name)
    return acquire_case(*row[:3], spec)


def _find(rows, kind, service):
    return next(r for r in rows if r["kind"] == kind and r["target"] == service)


@pytest.mark.parametrize(
    ("name", "service", "operator", "expected", "actual"),
    [
        ("stock_min_wrong", "stock", "minimum", 2, 9),
        ("ledger_distinct_wrong", "ledger", "distinct_count", 3, 4),
        ("quote_negative_trunc_wrong", "quote", "quotient_trunc", -3, -4),
    ],
)
def test_actual_new_operator_observations(name, service, operator, expected, actual):
    c = _case(name)
    metric = _find(c["records"], "timeseries_metrics", service)["payload"]
    assert c["business_spans"] == 30 and c["liveness_requests"] == 5
    assert len(metric["functional_observations"]) == 6
    assert all(
        r["equality_contract"]["operator"] == operator
        and r["expected"] == expected
        and r["actual"] == actual
        for r in metric["functional_observations"]
    )


def test_sqlite_terminal_failure_is_actual_busy_with_independent_liveness():
    c = _case("stock_sqlite_busy")
    runtime = _find(c["records"], "runtime_diagnostics", "stock")["payload"]
    assert runtime["sqlite_errorcodes"] == [sqlite3.SQLITE_BUSY] * 6
    assert all(
        r["operation"] == "min_available"
        and r["database_engine"] == "sqlite"
        and r["outcome"] == "EXCEPTION"
        for r in runtime["execution_observations"]
    )
    assert (
        _find(c["records"], "service_health", "stock")["payload"]["status_code"] == 200
    )


@pytest.mark.parametrize(
    "name",
    ["healthy_scope", "healthy_trace_unavailable", "healthy_nonroster_logs_missing"],
)
def test_clean_roster_not_global_no_fault(name):
    roots, decision, scope, complete = fixed_scope_check(_case(name)["records"], plan())
    assert (
        not roots
        and decision == "ABSTAIN"
        and scope == "OBSERVED_SCOPE_CLEAN"
        and complete
    )


@pytest.mark.parametrize(
    "name",
    [
        "healthy_missing_required_metrics",
        "healthy_missing_sqlite_terminal",
        "healthy_missing_queue_cell",
        "healthy_missing_health_cell",
    ],
)
def test_missing_applicable_current_cell_is_not_clean(name):
    roots, decision, scope, complete = fixed_scope_check(_case(name)["records"], plan())
    assert (
        not roots
        and decision == "ABSTAIN"
        and scope == "OBSERVED_SCOPE_INCOMPLETE"
        and not complete
    )


def test_queue_typed_actual_admission_outcomes():
    c = _case("mail_real_capacity_failure")
    resource = _find(c["records"], "resource_queue_metrics", "mail_queue")["payload"]
    assert resource["queue_capacity"] == resource["queue_depth"] == 1
    assert (
        resource["failed_enqueue_count"]
        == resource["blocked_enqueue_count"]
        == resource["enqueue_attempt_count"]
        == 6
    )
    roots, _, scope, _ = fixed_scope_check(c["records"], plan())
    assert roots == ["mail_queue"] and scope == "OBSERVED_SCOPE_FAULT"
