"""Paid diversified operational observations, never a fabricated service roster."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.investigator.adaptive_robust import _certify_root_causes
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

P = "postgresql_observation"
Q = "resource_queue_metrics"
C = "deployment_config_change"
M = "timeseries_metrics"
L = "application_logs"


def run(runner, menu, *, cost=None, budget=8, limit=8, opt=True):
    meter = Once(menu)
    tariffs = cost or dict.fromkeys(menu, 1)
    out = runner(
        available_probes=meter,
        now=NOW,
        max_probes=limit,
        max_cost_units=budget,
        probe_costs=tariffs,
        diversified_cross_check=opt,
    )
    assert meter.read == out["probed_kinds"]
    assert out["probe_cost_units"] == sum(tariffs[k] for k in meter.read) <= budget
    assert len(meter.read) <= limit
    return out


@pytest.mark.parametrize("runner", RUNNERS)
def test_green_http_can_hide_multiple_real_typed_faults(runner):
    menu = {
        H: [green("db"), green("queue"), green("config")],
        P: [rec(P, "db", {"reachable": True, "contended": True})],
        Q: [rec(Q, "queue", {"saturated": True})],
        C: [rec(C, "config", {"config_mismatch": True})],
    }
    legacy = run(runner, menu, opt=False)
    assert legacy["report"].decision == "NO_FAULT_CONFIRMED"
    out = run(runner, menu, budget=4, limit=4)
    assert {r["service"] for r in out["report"].root_causes} == {
        "db",
        "queue",
        "config",
    }
    assert out["probe_cost_units"] == 4
    assert out["certification_status"] == "PARTIALLY_CERTIFIED_DIRECT"
    assert not out["report"].recommendations
    assert not out["report"].evidence_summary["root_set_complete"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_missing_service_or_modality_does_not_become_green(runner):
    menu = {
        H: [green("db"), green("queue")],
        P: [rec(P, "db", {"reachable": True, "contended": False})],
        Q: [rec(Q, "queue", {"saturated": False})],
    }
    # The union of service names is covered, but individual source cells are
    # missing. The unknown applicability roster cannot establish a clear.
    for candidate in (menu, {**menu, Q: []}):
        out = run(runner, candidate)
        assert out["report"].decision == "ABSTAIN"
        assert not out["report"].evidence_summary[
            "diversified_crosscheck_observed_scope_complete"
        ]


@pytest.mark.parametrize("runner", RUNNERS)
def test_complete_observed_typed_cells_are_explicitly_limited_scope(runner):
    menu = {
        H: [green()],
        P: [rec(P, "compute", {"reachable": True, "contended": False})],
        Q: [rec(Q, "compute", {"saturated": False})],
        C: [rec(C, "compute", {"config_mismatch": False, "change_detected": False})],
    }
    out = run(runner, menu, budget=4)
    assert out["report"].decision == "ABSTAIN"
    assert "UNPROFILED_OPERATION_ROSTER_UNKNOWN" in out["report"].abstention_reasons
    summary = out["report"].evidence_summary
    assert summary["diversified_crosscheck_observed_scope_complete"]
    assert not summary["root_set_complete"]
    assert not summary["functional_operation_roster_complete"]
    assert (
        summary["diversified_crosscheck_no_fault_scope"]
        == "paid_current_measurement_cells_not_declared_operation_roster"
    )


@pytest.mark.parametrize("runner", RUNNERS)
def test_bound_mismatch_prioritizes_actual_trace_and_diverse_queue_measurement(runner):
    menu = {
        H: [green(), green("queue")],
        M: [sample(12, kind=M, inner=True)],
        Q: [rec(Q, "queue", {"saturated": True})],
        K: [rec(K, "compute", {"process_running": True}, source="ops.runtime")],
        L: [
            rec(
                L,
                "compute",
                {
                    "total_lines": 10,
                    "error_count": 0,
                    "error_ratio": 0.0,
                    "error_categories": {},
                },
            )
        ],
        T: [trace()],
    }
    out = run(
        runner, menu, cost={H: 1, M: 2, Q: 2, K: 2, L: 2, T: 3}, budget=8, limit=4
    )
    assert out["probed_kinds"] == [H, M, T, Q]
    assert out["probe_cost_units"] == 8
    assert {r["service"] for r in out["report"].root_causes} == {"compute", "queue"}
    assert [r["service"] for r in out["certifiable_root_causes"]] == ["queue"]
    assert out["certification_status"] == "PARTIALLY_CERTIFIED_DIRECT"
    assert not out["report"].recommendations


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(
    "required, functional, diverse",
    [
        (REQUIREMENTS, False, True),
        (None, True, True),
        (None, False, 1),
    ],
)
def test_invalid_mode_combination_rejected_before_observation(
    runner, required, functional, diverse
):
    menu = Once({H: [green()]})
    with pytest.raises(ValueError):
        runner(
            available_probes=menu,
            now=NOW,
            required_probes=required,
            functional_cross_check=functional,
            diversified_cross_check=diverse,
        )
    assert not menu.read


def test_invalid_direct_envelope_and_conflicting_owner_never_certify():
    valid = rec(Q, "compute", {"saturated": True}, ident="claimed")
    root = {
        "service": "compute",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": ["claimed"],
    }
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        abstention_reasons=(),
        hypotheses=(),
        root_causes=(root,),
        evidence_summary={},
    )
    assert _certify_root_causes(report, [valid], NOW)[0] == (root,)
    invalid = replace(valid, source_id="")
    other = rec(Q, "other", {"saturated": True}, ident="claimed")
    for batch in ([invalid], [valid, other]):
        assert not _certify_root_causes(report, batch, NOW)[0]


def test_incomplete_dependency_rejection_cannot_give_complete_typed_cert():
    valid = rec(Q, "queue", {"saturated": True})
    root = {
        "service": "queue",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": [valid.evidence_id],
    }
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        abstention_reasons=(),
        hypotheses=(),
        root_causes=(root,),
        evidence_summary={
            "root_set_scope": "observed_dependency_rejection_incomplete_cause"
        },
    )
    cert, _, status = _certify_root_causes(report, [valid], NOW)
    assert cert == (root,)
    assert status == "PARTIALLY_CERTIFIED_DIRECT"


@pytest.mark.parametrize("runner", RUNNERS)
def test_non_green_paths_are_not_reported_as_completed_diversification(runner):
    no_health = run(runner, {P: [rec(P, "db", {"reachable": True, "contended": True})]})
    assert no_health["report"].decision == "ABSTAIN"
    assert (
        no_health["report"].evidence_summary["diversified_crosscheck_scope"]
        == "observed_unprofiled_operational_evidence"
    )
    assert not no_health["certifiable_root_causes"]
    degraded = run(
        runner,
        {
            H: [
                rec(
                    H,
                    "db",
                    {
                        "healthy": False,
                        "status_code": 503,
                        "body_fields": {"database": "contended"},
                    },
                )
            ],
            P: [rec(P, "db", {"reachable": True, "contended": True})],
        },
    )
    assert (
        degraded["report"].evidence_summary["diversified_crosscheck_phase"]
        == "ordinary_adaptive_no_green_audit"
    )
    assert not degraded["report"].evidence_summary[
        "diversified_crosscheck_observed_scope_complete"
    ]
    assert not degraded["report"].recommendations
    assert degraded["certification_status"] == "PARTIALLY_CERTIFIED_DIRECT"
