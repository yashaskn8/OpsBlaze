import asyncio
import sqlite3

import pytest

from scripts.titan_inner_workload import capture_case, plan


def _case(name):
    p = plan()
    row = next(r for r in p["cases"] if r[0] == name)
    return asyncio.run(capture_case(*row[:4], p))


def _metrics(c):
    return {
        r["target"]: r["payload"]
        for r in c["records"]
        if r["kind"] == "timeseries_metrics"
    }


def _span_table(c):
    return {
        s["span_id"]: s
        for r in c["records"]
        if r["kind"] == "distributed_traces"
        for s in r["payload"]["spans"]
    }


def test_inner_return_survives_actual_failed_transport():
    c = _case("quote_computed_wrong_rejected")
    assert c["request_spans"] == 21
    spans = _span_table(c)
    metrics = _metrics(c)["quote"]
    assert metrics["completed_sample_count"] == metrics["contract_failures"] == 6
    for trial, execution in zip(
        metrics["functional_observations"],
        metrics["execution_observations"],
        strict=True,
    ):
        scope = trial["enclosing_span"]
        wrapper = spans[scope["span_id"]]
        assert wrapper["trace_id"] == scope["trace_id"]
        assert wrapper["service"] == "quote"
        assert wrapper["status_code"] == 503
        assert wrapper["outcome"] == "other_failure"
        assert (
            wrapper["started_ns"]
            <= scope["started_ns"]
            <= scope["ended_ns"]
            <= wrapper["ended_ns"]
        )
        assert trial["trial_id"] == execution["trial_id"] != wrapper["span_id"]
        assert (
            execution["outcome"] == "RETURNED"
            and execution["dependency_attempts"] == []
        )
        assert (
            execution["enclosing_span"] == scope
            and trial["actual"] != trial["expected"]
        )


def test_independently_checked_local_math_does_not_blame_inherited_input():
    m = _metrics(_case("stock_wrong_propagates_correct_transform"))
    assert m["stock"]["contract_failures"] == 6
    assert all(m[s]["contract_failures"] == 0 for s in ("quote", "fulfill", "front"))
    for service in ("quote", "fulfill", "front"):
        assert all(
            sum(r["equality_contract"]["operands"]) == r["actual"]
            for r in m[service]["functional_observations"]
        )


def test_mixed_native_lock_and_queue_timeout():
    c = _case("stock_lock_and_capacity_full")
    m = _metrics(c)
    assert all(
        r["sqlite_errorcode"] == sqlite3.SQLITE_BUSY
        for r in m["stock"]["execution_observations"]
    )
    assert all(
        r["exception_type"] == "TimeoutError"
        for r in m["capacity"]["execution_observations"]
    )
    queue = next(
        r["payload"] for r in c["records"] if r["kind"] == "resource_queue_metrics"
    )
    assert (
        queue["saturated"] is True
        and queue["queue_depth"] == 1
        and queue["queue_wait_ms"] > 0
    )


@pytest.mark.parametrize(
    "name",
    [
        "quote_wrapped_rejection_trace_missing",
        "fulfill_wrapped_rejection_probe_missing",
    ],
)
def test_inner_and_outer_scope_loss_are_distinct(name):
    c = _case(name)
    m = _metrics(c)
    span_sites = {x["service"] for x in _span_table(c).values()}
    if name == "quote_wrapped_rejection_trace_missing":
        assert "quote" not in span_sites and m["quote"]["contract_failures"] == 6
    else:
        assert "fulfill" not in m and "fulfill" in span_sites


def test_explicit_frozen_required_probe_contracts_match_real_static_local_inputs():
    p = plan()
    m = _metrics(_case("healthy"))
    assert (
        sum(p["authorized_probes"][k] for k in p["fixed_matched_probe_order"])
        <= p["adaptive_budget"]["max_cost_units"]
    )
    for service, operation, operator, operands in p["required_probes"][
        "timeseries_metrics"
    ]:
        trials = m[service]["functional_observations"]
        assert trials
        assert all(
            t["operation"] == operation
            and t["equality_contract"] == {"operator": operator, "operands": operands}
            for t in trials
        )
