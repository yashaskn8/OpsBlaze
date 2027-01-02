"""A profile-free audit buys observations; it never invents a contract roster."""

from dataclasses import replace

import pytest

from tests.test_required_functional_probes import (
    NOW,
    REQUIREMENTS,
    RUNNERS,
    H,
    K,
    Once,
    T,
    green,
    rec,
    sample,
    trace,
)

M = "timeseries_metrics"


def run(runner, rows, *, bound=8, menu=None, opt_in=True, prices=None):
    meter = Once({H: [green()], K: rows} if menu is None else menu)
    costs = prices or dict.fromkeys(meter, 1)
    out = runner(
        available_probes=meter,
        now=NOW,
        max_probes=8,
        max_cost_units=bound,
        probe_costs=costs,
        functional_cross_check=opt_in,
    )
    assert out["probed_kinds"] == meter.read
    assert out["probe_cost_units"] == sum(costs[k] for k in meter.read) <= bound
    return out


@pytest.mark.parametrize("runner", RUNNERS)
def test_opt_in_detects_green_arithmetic_mismatch_and_preserves_default(runner):
    legacy = run(runner, [sample(12)], opt_in=False)
    assert legacy["report"].decision == "NO_FAULT_CONFIRMED"
    assert legacy["probed_kinds"] == [H]
    out = run(runner, [sample(12)])
    assert out["probed_kinds"] == [H, K]
    assert out["report"].decision == "RECOMMEND_RECOVERY"
    assert [r["service"] for r in out["report"].root_causes] == ["compute"]
    assert not out["certifiable_root_causes"]
    summary = out["report"].evidence_summary
    assert (
        summary["functional_crosscheck_observations"][0]["status"]
        == "OBSERVED_MISMATCH"
    )
    assert not summary["functional_operation_roster_complete"]
    assert not summary["root_set_complete"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_verified_clean_scope_does_not_establish_an_unknown_operation_roster(runner):
    clean = run(runner, [sample()])
    assert clean["report"].decision == "NO_FAULT_CONFIRMED"
    summary = clean["report"].evidence_summary
    assert summary["functional_crosscheck_observed_scope_complete"]
    assert not summary["functional_operation_roster_complete"]
    assert not summary["root_set_complete"]
    assert clean["probed_kinds"] == [H, K]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(
    "rows",
    [
        [],
        [sample(age=500)],
        [sample(availability="MISSING")],
        [sample(availability="UNAVAILABLE")],
        [sample(source="unregistered")],
        [sample(kind=M)],
        [sample(operator="eval")],
        [sample(expected=8, actual=8)],
        [replace(sample(), sha256="0" * 64)],
        [
            sample(ident="old", age=1),
            sample(ident="latest", availability="UNAVAILABLE"),
        ],
        [sample(ident="left"), sample(actual=12, ident="right")],
        [rec(K, "compute", {"process_running": True}, source="ops.runtime")],
    ],
)
def test_unobservable_or_contradictory_cells_are_not_functional_clear(runner, rows):
    out = run(runner, rows)
    assert out["report"].decision != "NO_FAULT_CONFIRMED"
    assert not out["report"].evidence_summary[
        "functional_crosscheck_observed_scope_complete"
    ]
    assert not out["report"].recommendations


@pytest.mark.parametrize("runner", RUNNERS)
def test_paid_mismatch_wrapper_has_priority_over_speculative_modality(runner):
    prices = {H: 1, K: 1, M: 2, T: 3}
    menu = {
        H: [green()],
        K: [sample(12, inner=True)],
        M: [sample(kind=M)],
        T: [trace()],
    }
    constrained = run(runner, [], bound=5, menu=menu, prices=prices)
    assert constrained["probed_kinds"] == [H, K, T]
    assert constrained["report"].decision == "RECOMMEND_RECOVERY"
    assert not constrained["report"].evidence_summary[
        "functional_crosscheck_observed_scope_complete"
    ]
    assert [r["service"] for r in constrained["report"].root_causes] == ["compute"]
    assert not constrained["certifiable_root_causes"]
    no_trace = run(runner, [], bound=2, menu=menu, prices=prices)
    assert no_trace["probed_kinds"] == [H, K]
    assert no_trace["report"].decision != "NO_FAULT_CONFIRMED"


@pytest.mark.parametrize("runner", RUNNERS)
def test_clean_inner_trial_requires_actual_bound_trace(runner):
    no_trace = run(runner, [sample(inner=True)])
    assert no_trace["report"].decision == "ABSTAIN"
    good = run(runner, [], menu={H: [green()], K: [sample(inner=True)], T: [trace()]})
    assert good["probed_kinds"] == [H, K, T]
    assert good["report"].decision == "NO_FAULT_CONFIRMED"
    refs = good["report"].evidence_summary["functional_crosscheck_observations"][0][
        "supporting_evidence_ids"
    ]
    assert set(refs) == {K + "-compute", T + "-compute"}


@pytest.mark.parametrize("runner", RUNNERS)
def test_missing_paid_modality_or_green_service_never_implies_scope_complete(runner):
    for menu in (
        {H: [green()], K: [sample()], M: []},
        {H: [green(), green("other")], K: [sample()]},
        {H: [green()]},
        {
            H: [green()],
            K: [sample()],
            M: [rec(M, "compute", {"functional_observation_available": False})],
        },
    ):
        out = run(runner, [], menu=menu)
        assert out["report"].decision == "ABSTAIN"
        assert not out["report"].evidence_summary[
            "functional_crosscheck_observed_scope_complete"
        ]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(
    "opt,required", [(1, None), ("true", None), (True, REQUIREMENTS)]
)
def test_ambiguous_policy_rejected_before_read(runner, opt, required):
    meter = Once({H: [green()], K: [sample()]})
    with pytest.raises(ValueError):
        runner(
            available_probes=meter,
            now=NOW,
            functional_cross_check=opt,
            required_probes=required,
        )
    assert not meter.read


@pytest.mark.parametrize("runner", RUNNERS)
def test_degraded_investigation_prioritizes_paid_mismatch_proof(runner):
    menu = {
        H: [
            rec(
                H,
                "compute",
                {
                    "healthy": False,
                    "status_code": 503,
                    "body_fields": {"error": "packet loss"},
                },
            )
        ],
        M: [sample(12, kind=M, inner=True)],
        K: [rec(K, "compute", {"process_running": True}, source="ops.runtime")],
        T: [trace()],
    }
    out = run(runner, [], menu=menu, bound=5, prices={H: 1, M: 1, K: 1, T: 3})
    assert out["probed_kinds"] == [H, M, T]
    assert out["report"].decision == "RECOMMEND_RECOVERY"
    assert {r["service"] for r in out["report"].root_causes} == {"compute"}
    assert not out["certifiable_root_causes"]
    pending = run(runner, [], menu=menu, bound=2, prices={H: 1, M: 1, K: 1, T: 3})
    assert pending["probed_kinds"] == [H, M]
    assert pending["report"].evidence_summary[
        "functional_crosscheck_pending_bound_trials"
    ]
    assert not pending["report"].evidence_summary["root_set_complete"]
    assert not pending["report"].recommendations


def test_new_direct_conflict_scope_keeps_independent_typed_certificate_partial():
    from types import SimpleNamespace

    from backend.investigator.adaptive_robust import _certify_root_causes

    receipt = rec("resource_queue_metrics", "queue", {"saturated": True})
    root = {
        "service": "queue",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": [receipt.evidence_id],
    }
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        abstention_reasons=(),
        hypotheses=(),
        root_causes=(root,),
        evidence_summary={
            "disputed_direct_mechanisms": [
                {"service": "other", "fault_class": "database_contention"}
            ]
        },
    )
    cert, _, status = _certify_root_causes(report, [receipt], NOW)
    assert cert == (root,)
    assert status == "PARTIALLY_CERTIFIED_DIRECT"
