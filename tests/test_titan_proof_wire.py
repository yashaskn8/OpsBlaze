from datetime import datetime

import pytest

from scripts.titan_proof_wire import capture_case, fixed_scope, normalize, plan


def _case(name):
    p = plan()
    row = next(r for r in p["cases"] if r[0] == name)
    return capture_case(*row[:4], p)


def _record(c, kind, service):
    return next(r for r in c["records"] if r["kind"] == kind and r["target"] == service)


@pytest.mark.parametrize(
    ("case", "service", "expected", "actual"),
    [
        ("invoice_nested_wrong", "invoice", 26, 22),
        ("refund_nested_wrong", "refund", -3, -4),
    ],
)
def test_actual_bound_inner_mismatch_and_outer_rejection(
    case, service, expected, actual
):
    c = _case(case)
    rows = _record(c, "timeseries_metrics", service)["payload"][
        "functional_observations"
    ]
    spans = {
        s["span_id"]: s
        for r in c["records"]
        if r["kind"] == "distributed_traces"
        for s in r["payload"]["spans"]
    }
    assert len(rows) == 3
    for row in rows:
        wrapper = spans[row["enclosing_span"]["span_id"]]
        assert row["actual"] == actual and row["expected"] == expected
        assert wrapper["status_code"] == 503 and wrapper["outcome"] == "other_failure"
        assert row["trial_id"] != wrapper["span_id"]
        assert (
            wrapper["started_ns"]
            <= row["enclosing_span"]["started_ns"]
            <= row["enclosing_span"]["ended_ns"]
            <= wrapper["ended_ns"]
        )


def test_two_real_bound_operations_share_one_pinned_source_epoch():
    c = _case("dual_bound_wrong")
    records = normalize(
        c["records"], c["profile"], datetime.fromisoformat(c["observed_at"])
    )
    raw = [r for r in records if "spans" in r.payload]
    assert len(raw) == 3
    assert {r.source_id for r in raw} == {"proof:bound:registered_trace"}
    assert {r.source_version for r in raw} == {"request-trace-v1"}
    assert {r.target_version for r in raw} == {None}
    assert len({r.ingested_at for r in raw}) == 1
    assert all(
        {s["service"] for s in r.payload["spans"]} == {"gateway", "invoice", "refund"}
        for r in raw
    )


@pytest.mark.parametrize("name", ["bound_clean", "mixed_clean", "typed_clean"])
def test_complete_fixed_scope_clean_is_not_global_clear(name):
    p = plan()
    c = _case(name)
    cfg = p["profiles"][c["profile"]]
    r = fixed_scope([x for x in c["records"] if x["kind"] in cfg["fixed_proof"]], cfg)
    assert r == ([], "ABSTAIN", "OBSERVED_SCOPE_CLEAN", True)


@pytest.mark.parametrize(
    "name",
    ["bound_clean_trace_missing", "bound_clean_metric_missing", "overbudget_clean"],
)
def test_missing_or_unaffordable_proof_cannot_clear_scope(name):
    p = plan()
    c = _case(name)
    cfg = p["profiles"][c["profile"]]
    r = fixed_scope([x for x in c["records"] if x["kind"] in cfg["fixed_proof"]], cfg)
    assert r == ([], "ABSTAIN", "OBSERVED_SCOPE_INCOMPLETE", False)


def test_infeasible_profile_physically_exceeds_caps_and_fixed_stays_bounded():
    p = plan()
    cfg = p["profiles"]["overbudget"]
    kinds = set(cfg["observation_roster"]) | {"distributed_traces"}
    assert len(kinds) == 5 and sum(p["authorized_probes"][k] for k in kinds) == 10
    for name in ("fixed_proof", "fixed_typed"):
        assert len(cfg[name]) <= p["budget"]["max_probes"]
        assert (
            sum(p["authorized_probes"][k] for k in cfg[name])
            <= p["budget"]["max_cost_units"]
        )
