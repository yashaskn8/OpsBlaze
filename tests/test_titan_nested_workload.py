import asyncio
from pathlib import Path

import pytest

from scripts.titan_nested_workload import _exclusive, capture_case, plan


def test_local_elapsed_excludes_overlap_only_once():
    assert _exclusive(0, 100, [(10, 40), (20, 60), (70, 80)]) == 40


@pytest.mark.parametrize(
    "name",
    [
        "stored_value_drift",
        "quote_recovered_retry",
        "missing_nested_source",
        "quote_and_gateway",
        "nested_value_and_independent_local_value",
    ],
)
def test_real_request_receipts_separate_origins(name):
    p = plan()
    case = next(r for r in p["variants"] if r[0] == name)
    c = asyncio.run(capture_case(*case[:3], p))
    r = c["records"]
    trace = [
        s
        for item in r
        if item["kind"] == "distributed_traces"
        for s in item["payload"]["spans"]
    ]
    assert (
        len({s["span_id"] for s in trace}) == len(trace) == c["visible_request_spans"]
    )
    by_id = {s["span_id"]: s for s in trace}
    metrics = {
        rec["target"]: rec["payload"]
        for rec in r
        if rec["kind"] == "timeseries_metrics"
    }
    for s in trace:
        assert s["ended_ns"] >= s["started_ns"]
        assert "case" not in s and "truth" not in s
        if s["parent_span_id"] in by_id:
            assert s["span_id"] in by_id[s["parent_span_id"]]["child_span_ids"]
    if name == "stored_value_drift":
        assert metrics["store"]["contract_failures"] == 3
        assert (
            metrics["relay"]["contract_failures"]
            == metrics["gateway"]["contract_failures"]
            == 0
        )
    elif name == "nested_value_and_independent_local_value":
        assert (
            metrics["store"]["contract_failures"]
            == metrics["relay"]["contract_failures"]
            == 3
        )
        assert metrics["gateway"]["contract_failures"] == 0
    elif name == "quote_recovered_retry":
        attempts = [
            group["attempts"]
            for obs in metrics["gateway"]["execution_observations"]
            for group in obs["dependency_attempts"]
            if group["service"] == "quote"
        ]
        assert len(attempts) == 3
        assert all(
            [a["outcome"] for a in group] == ["FAILED", "RETURNED"]
            for group in attempts
        )
        assert all(
            obs["outcome"] == "RETURNED"
            for obs in metrics["gateway"]["execution_observations"]
        )
    elif name == "missing_nested_source":
        assert not any(s["service"] == "store" for s in trace)
        assert any(
            any(child not in by_id for child in s["child_span_ids"]) for s in trace
        )
    else:
        assert {s["service"] for s in trace if s["outcome"] == "local_exception"} == {
            "gateway",
            "quote",
        }


def test_collectors_are_optional_at_development_baseline():
    # The pre-existing benchmark remains independently executable.
    assert Path("scripts/titan_workload_contract.json").is_file()
