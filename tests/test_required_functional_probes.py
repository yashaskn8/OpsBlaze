"""Budgeted explicit functional-witness obligations after green transport."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.investigator.adaptive_robust import (
    _certify_root_causes,
    run_robust_adaptive_investigation,
)
from backend.investigator.belief_investigator import run_belief_state_investigation
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
K = "runtime_diagnostics"
H = "service_health"
T = "distributed_traces"
REQUIREMENTS = {K: (("compute", "total", "sum", (3, 4)),)}
RUNNERS = [run_robust_adaptive_investigation, run_belief_state_investigation]


def rec(
    kind, service, payload, *, source=None, ident=None, age=0, availability="OBSERVED"
):
    return build_evidence_record(
        source_kind=kind,
        target_service=service,
        source_id=source or kind,
        payload=payload,
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW,
        availability=availability,
        evidence_id=ident or kind + "-" + service,
    )


def green(service="compute"):
    return rec(H, service, {"healthy": True, "status_code": 200})


def sample(
    actual=7,
    *,
    operation="total",
    operator="sum",
    operands=(3, 4),
    expected=7,
    inner=False,
    service="compute",
    kind=K,
    source="ops.runtime",
    **opts,
):
    row = {
        "trial_id": "op",
        "operation": operation,
        "expected": expected,
        "actual": actual,
        "equality_contract": {"operator": operator, "operands": list(operands)},
    }
    execution = {
        "trial_id": "op",
        "operation": operation,
        "outcome": "RETURNED",
        "dependency_attempts": [],
    }
    if inner:
        wrapper = {
            "trace_id": "req",
            "span_id": "outer",
            "started_ns": 2,
            "ended_ns": 3,
        }
        row["enclosing_span"] = wrapper
        execution["enclosing_span"] = wrapper
    data = {
        "functional_observations": [row],
        "execution_observations": [execution],
        "attempted_sample_count": 1,
        "completed_sample_count": 1,
        "contract_failures": int(actual != expected),
    }
    return rec(kind, service, data, source=source, **opts)


def trace(**opts):
    row = {
        "trace_id": "req",
        "span_id": "outer",
        "parent_span_id": None,
        "service": "compute",
        "started_ns": 0,
        "ended_ns": 5,
        "status_code": 200,
        "outcome": "success",
        "child_span_ids": [],
        "failed_dependency_span_ids": [],
        "contract_violations": 0,
        "budget_ms": None,
        **opts,
    }
    return rec(T, "compute", {"spans": [row]})


class Once(dict):
    def __init__(self, *args):
        super().__init__(*args)
        self.read = []

    def get(self, kind, default=None):
        assert kind not in self.read
        self.read.append(kind)
        return super().get(kind, default)


def investigate(
    runner, rows, *, bound=3, required=REQUIREMENTS, menu=None, trace_row=None
):
    if menu is None:
        menu = {H: [green()], K: rows}
        if trace_row is not None:
            menu[T] = [trace_row]
    meter = Once(menu)
    result = runner(
        available_probes=meter,
        required_probes=required,
        now=NOW,
        max_probes=bound,
        max_cost_units=bound,
        probe_costs={k: 1 for k in menu},
    )
    assert result["probed_kinds"] == meter.read
    assert result["probe_cost_units"] == len(meter.read) <= bound
    return result


@pytest.mark.parametrize("runner", RUNNERS)
def test_green_early_stop_only_without_declared_obligation(runner):
    legacy = investigate(runner, [sample(12)], required=None)
    assert legacy["report"].decision == "NO_FAULT_CONFIRMED"
    assert legacy["probed_kinds"] == [H]
    corrected = investigate(runner, [sample(12)])
    assert corrected["probed_kinds"] == [K, H]
    assert corrected["report"].decision == "RECOMMEND_RECOVERY"
    assert {r["service"] for r in corrected["report"].root_causes} == {"compute"}
    assert not corrected["certifiable_root_causes"]
    assert not corrected["report"].recommendations
    assert (
        corrected["report"].evidence_summary["required_probe_assessment"][0]["status"]
        == "OBSERVED_MISMATCH"
    )
    clean = investigate(runner, [sample()])
    assert clean["report"].decision == "NO_FAULT_CONFIRMED"
    assert clean["report"].evidence_summary["required_probe_observation_complete"]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(
    "rows",
    [
        [],
        [sample(age=500)],
        [sample(availability="MISSING")],
        [sample(availability="UNAVAILABLE")],
        [sample(operation="different")],
        [sample(operator="unsupported")],
        [sample(expected=8, actual=8)],
        [sample(operator="product", operands=(1, 7))],
        [sample(service="other")],
        [sample(source="unregistered")],
        [sample(kind="timeseries_metrics")],
        [sample(expected=7.0, actual=7.0)],
        [replace(sample(), sha256="0" * 64)],
        [
            sample(ident="old", age=1),
            sample(ident="missing", availability="UNAVAILABLE"),
        ],
        [sample(ident="a"), sample(actual=8, ident="b")],
    ],
)
def test_unknown_or_unrelated_trial_cannot_confirm_no_fault(runner, rows):
    out = investigate(runner, rows)
    rep = out["report"]
    assert rep.decision != "NO_FAULT_CONFIRMED"
    assert not rep.evidence_summary["required_probe_observation_complete"]
    assert (
        rep.evidence_summary["required_probe_assessment"][0]["status"] == "UNOBSERVED"
    )
    assert not rep.recommendations


@pytest.mark.parametrize("runner", RUNNERS)
def test_explicit_inner_trial_must_buy_and_bind_actual_wrapper(runner):
    for actual in (7, 12):
        missing = investigate(runner, [sample(actual, inner=True)])
        assert missing["report"].decision == "ABSTAIN"
        assert not missing["report"].evidence_summary[
            "required_probe_observation_complete"
        ]
        bad = investigate(
            runner, [sample(actual, inner=True)], trace_row=trace(service="wrong")
        )
        assert bad["report"].decision == "ABSTAIN"
        assert not bad["report"].evidence_summary["required_probe_observation_complete"]
        full = investigate(runner, [sample(actual, inner=True)], trace_row=trace())
        assert full["probed_kinds"] == [K, T, H]
        assert full["report"].decision == (
            "NO_FAULT_CONFIRMED" if actual == 7 else "RECOMMEND_RECOVERY"
        )
        assessment = full["report"].evidence_summary["required_probe_assessment"][0]
        assert assessment["status"] == (
            "OBSERVED_MATCH" if actual == 7 else "OBSERVED_MISMATCH"
        )
        assert set(assessment["supporting_evidence_ids"]) == {
            K + "-compute",
            T + "-compute",
        }
        assert not full["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_required_unavailable_or_budget_insufficient_never_claims_green(runner):
    menu = {H: [green()]}
    missing = investigate(runner, [], menu=menu)
    assert missing["probed_kinds"] == [H]
    assert missing["report"].decision == "ABSTAIN"
    limited = investigate(runner, [sample(inner=True)], bound=1, trace_row=trace())
    assert limited["probed_kinds"] == [K]
    assert limited["report"].decision != "NO_FAULT_CONFIRMED"
    assert not limited["report"].evidence_summary["required_probe_observation_complete"]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(
    "requirement",
    [
        {K: (("compute", "total", "sum", (True, 4)),)},
        {K: (("compute", "total", "sum", ()),)},
        {"application_logs": (("compute", "total", "sum", (3, 4)),)},
        {K: (("compute", "total", "eval", (3, 4)),)},
        {K: (("compute", "total", "sum", (3, 4)),) * 2},
    ],
)
def test_invalid_declaration_rejected_before_read(runner, requirement):
    menu = Once({H: [green()], K: [sample()]})
    with pytest.raises(ValueError):
        runner(available_probes=menu, required_probes=requirement, now=NOW)
    assert not menu.read


def test_partial_typed_root_cannot_be_reported_as_complete_under_missing_requirement():
    receipt = rec("resource_queue_metrics", "queue", {"saturated": True})
    typed = {
        "service": "queue",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": [receipt.evidence_id],
    }
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        abstention_reasons=(),
        hypotheses=(),
        root_causes=(typed,),
        evidence_summary={"required_probe_observation_complete": False},
    )
    cert, _, status = _certify_root_causes(report, [receipt], NOW)
    assert cert == (typed,)
    assert status == "PARTIALLY_CERTIFIED_DIRECT"
