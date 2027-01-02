"""Declared proof actions are charged and actual current bindings are verified."""

import pytest

from tests.test_declared_observation_roster import (
    NOW,
    RUNNERS,
    C,
    M,
    Once,
    Q,
    T,
    arithmetic,
    declaration,
    queue_payload,
    row,
)

TRACE_IDENTITY = ("gateway", "trace-scope", "collector-v1", None)


def expected(service):
    return (service, "total", "sum", (3, 4))


def bound_sample(service, trace_id, wrapper, trial, actual):
    binding = {"trace_id": trace_id, "span_id": wrapper, "started_ns": 3, "ended_ns": 4}
    return row(
        M,
        service,
        {
            "functional_observations": [
                {
                    "trial_id": trial,
                    "operation": "total",
                    "expected": 7,
                    "actual": actual,
                    "equality_contract": {"operator": "sum", "operands": [3, 4]},
                    "enclosing_span": binding,
                }
            ],
            "execution_observations": [
                {
                    "trial_id": trial,
                    "operation": "total",
                    "outcome": "RETURNED",
                    "dependency_attempts": [],
                    "enclosing_span": binding,
                }
            ],
            "attempted_sample_count": 1,
            "completed_sample_count": 1,
            "contract_failures": int(actual != 7),
        },
    )


def wrapper_trace(service, trace_id, wrapper, *, source="trace-scope", obs=0, ingest=0):
    root = "gateway-" + trace_id

    def span(s, ident, parent, start, end, children):
        return {
            "trace_id": trace_id,
            "span_id": ident,
            "parent_span_id": parent,
            "service": s,
            "started_ns": start,
            "ended_ns": end,
            "status_code": 200,
            "outcome": "success",
            "child_span_ids": children,
            "failed_dependency_span_ids": [],
            "contract_violations": 0,
            "budget_ms": None,
        }

    return row(
        T,
        "gateway",
        {
            "spans": [
                span("gateway", root, None, 0, 10, [wrapper]),
                span(service, wrapper, root, 1, 8, []),
            ]
        },
        source=source,
        revision=None,
        ident="trace-" + trace_id,
        obs=obs,
        ingest=ingest,
    )


def run(runner, menu, roster, req, proof, prices, budget, calls=8):
    meter = Once(menu)
    out = runner(
        available_probes=meter,
        observation_roster=roster,
        required_probes=req,
        observation_proof_dependencies=proof,
        now=NOW,
        probe_costs=prices,
        max_probes=calls,
        max_cost_units=budget,
    )
    assert out["probed_kinds"] == meter.read
    assert out["probe_cost_units"] == sum(prices[k] for k in meter.read) <= budget
    assert len(meter.read) <= calls
    assert out["report"].decision != "NO_FAULT_CONFIRMED"
    assert not out["report"].recommendations
    assert not out["report"].evidence_summary["root_set_complete"]
    return out


@pytest.mark.parametrize("runner", RUNNERS)
def test_portfolio_skips_primary_whose_declared_proof_cannot_fit(runner):
    a = declaration("a", M, ("integer_operation",))
    b = declaration("b", M, ("integer_operation",))
    roster = {M: (a, b), Q: (declaration("queue", Q, ("queue_admission",)),)}
    req = {M: (expected("a"), expected("b"))}
    proofs = ((M, a, TRACE_IDENTITY), (M, b, TRACE_IDENTITY))
    menu = {
        M: [
            bound_sample("a", "req-a", "wrapper-a", "trial-a", 8),
            bound_sample("b", "req-b", "wrapper-b", "trial-b", 9),
        ],
        T: [
            wrapper_trace("a", "req-a", "wrapper-a"),
            wrapper_trace("b", "req-b", "wrapper-b"),
        ],
        Q: [row(Q, "queue", queue_payload(True))],
    }
    prices = {M: 3, T: 3, Q: 2}
    previous = run(runner, menu, roster, req, None, prices, 4, 2)
    assert previous["probed_kinds"] == [M]
    assert (
        previous["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_INCOMPLETE"
    )
    proof_aware = run(runner, menu, roster, req, proofs, prices, 4, 2)
    assert proof_aware["probed_kinds"] == [Q]
    summary = proof_aware["report"].evidence_summary
    assert summary["observation_roster_status"] == "OBSERVED_SCOPE_FAULT"
    assert not summary["observation_roster_complete"]
    assert [f["service"] for f in summary["observation_roster_findings"]] == ["queue"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_shared_paid_trace_epoch_closes_distinct_current_bindings_once(runner):
    a = declaration("a", M, ("integer_operation",))
    b = declaration("b", M, ("integer_operation",))
    roster = {M: (a, b)}
    req = {M: (expected("a"), expected("b"))}
    proofs = ((M, a, TRACE_IDENTITY), (M, b, TRACE_IDENTITY))
    menu = {
        M: [
            bound_sample("a", "req-a", "wrapper-a", "trial-a", 7),
            bound_sample("b", "req-b", "wrapper-b", "trial-b", 9),
        ],
        T: [
            wrapper_trace("a", "req-a", "wrapper-a"),
            wrapper_trace("b", "req-b", "wrapper-b"),
        ],
    }
    out = run(runner, menu, roster, req, proofs, {M: 2, T: 3}, 5, 2)
    assert out["probed_kinds"] == [M, T]
    s = out["report"].evidence_summary
    assert s["observation_roster_complete"]
    assert s["observation_roster_status"] == "OBSERVED_SCOPE_FAULT"
    cells = {c["service"]: c for c in s["observation_roster_assessment"]}
    assert cells["a"]["status"] == "OBSERVED_MATCH"
    assert cells["b"]["status"] == "OBSERVED_MISMATCH"
    assert "trace-req-a" in cells["a"]["supporting_evidence_ids"]
    assert "trace-req-b" in cells["b"]["supporting_evidence_ids"]
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_actual_trace_from_wrong_declared_source_cannot_finish_dependency(runner):
    a = declaration("a", M, ("integer_operation",))
    roster = {M: (a,)}
    req = {M: (expected("a"),)}
    proof = ((M, a, TRACE_IDENTITY),)
    menu = {
        M: [bound_sample("a", "req-a", "wrapper-a", "trial-a", 8)],
        T: [wrapper_trace("a", "req-a", "wrapper-a", source="wrong-scope")],
    }
    out = run(runner, menu, roster, req, proof, {M: 2, T: 3}, 5, 2)
    assert out["probed_kinds"] == [M, T]
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_INCOMPLETE"
    )
    assert not out["report"].root_causes
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_latest_unavailable_trace_epoch_blocks_older_valid_receipt(runner):
    a = declaration("a", M, ("integer_operation",))
    missing = row(
        T,
        "gateway",
        {},
        source="trace-scope",
        revision=None,
        availability="UNAVAILABLE",
        ident="later",
    )
    menu = {
        M: [bound_sample("a", "req-a", "wrapper-a", "trial-a", 8)],
        T: [wrapper_trace("a", "req-a", "wrapper-a", obs=3, ingest=3), missing],
    }
    out = run(
        runner,
        menu,
        {M: (a,)},
        {M: (expected("a"),)},
        ((M, a, TRACE_IDENTITY),),
        {M: 2, T: 3},
        5,
    )
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_INCOMPLETE"
    )
    assert not out["report"].root_causes


@pytest.mark.parametrize("runner", RUNNERS)
def test_declared_enclosing_requirement_not_met_by_actual_standalone_trial(runner):
    cell = declaration("compute", M, ("integer_operation",))
    # arithmetic() is a genuine standalone minimum observation with no enclosing span.
    out = run(
        runner,
        {M: [arithmetic()], T: []},
        {M: (cell,)},
        {M: (("compute", "minimum", "minimum", (8, 3, 5)),)},
        ((M, cell, TRACE_IDENTITY),),
        {M: 2, T: 3},
        5,
    )
    assert out["probed_kinds"] == [M]
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_INCOMPLETE"
    )


@pytest.mark.parametrize("runner", RUNNERS)
def test_invalid_proof_dependency_rejects_before_read(runner):
    q = declaration("queue", Q, ("queue_admission",))
    meter = Once({Q: [row(Q, "queue", queue_payload(True))]})
    with pytest.raises(ValueError):
        runner(
            available_probes=meter,
            now=NOW,
            observation_roster={Q: (q,)},
            observation_proof_dependencies=((Q, q, TRACE_IDENTITY),),
        )
    assert not meter.read


@pytest.mark.parametrize("runner", RUNNERS)
def test_registered_loaded_revision_matches_only_independent_declared_expected(runner):
    c = declaration("config", C, ("config_version", "v1"), source="ops.config")
    payload = {
        "config_measurement_available": True,
        "configuration_measurement_scope": "registered_loaded_revision",
        "expected_loaded_revision": "v1",
        "observed_loaded_revision": "v2",
        "config_mismatch": True,
    }
    out = run(
        runner,
        {C: [row(C, "config", payload, source="ops.config")]},
        {C: (c,)},
        None,
        None,
        {C: 1},
        1,
    )
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_FAULT"
    )
    wrong = {**payload, "expected_loaded_revision": "v2", "config_mismatch": False}
    out = run(
        runner,
        {C: [row(C, "config", wrong, source="ops.config")]},
        {C: (c,)},
        None,
        None,
        {C: 1},
        1,
    )
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_INCOMPLETE"
    )
