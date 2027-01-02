"""Evidence obligations must not be displaced by optional information gain."""

import pytest

from backend.investigator.adaptive_diagnosis import (
    DiagnosticTrainingCase,
    ProbeSpec,
    run_diagnostic_investigation,
)

SPECS = {
    "telemetry_freshness": ProbeSpec(
        "telemetry_freshness", 1, 10, ("FRESH", "STALE", "UNKNOWN")
    ),
    "witness": ProbeSpec("witness", 2, 30, ("alpha", "beta", "UNKNOWN")),
    "cheap_hint": ProbeSpec("cheap_hint", 1, 1, ("alpha", "beta")),
}
CASES = tuple(
    DiagnosticTrainingCase(
        value,
        "test",
        {"telemetry_freshness": "FRESH", "witness": value, "cheap_hint": value},
        value,
        "PROPOSE",
        False,
    )
    for value in ("alpha", "beta")
)


def run(values, **kwargs):
    return run_diagnostic_investigation(
        CASES,
        values.get,
        probe_specs=SPECS,
        required_probes=("telemetry_freshness", "witness"),
        **kwargs,
    )


@pytest.mark.parametrize("case", CASES)
def test_required_witness_survives_budget_that_cannot_afford_a_redundant_hint(case):
    result = run(case.observations, max_probes=2, max_cost_units=3)
    assert result["root_cause"] == case.root_cause
    assert result["decision"] == "PROPOSE"
    assert [s["probe"] for s in result["trace"]] == ["telemetry_freshness", "witness"]
    assert result["probe_cost_units"] == 3
    assert result["required_evidence"]["status"] == "COMPLETE"
    assert result["required_evidence"]["unmet_probes"] == []


@pytest.mark.parametrize("value", [None, "UNKNOWN"])
def test_failed_required_witness_never_becomes_support(value):
    result = run(
        {**CASES[0].observations, "witness": value}, max_probes=3, max_cost_units=4
    )
    assert result["decision"] == "ABSTAIN"
    assert result["root_cause"] == "ABSTAIN"
    assert result["required_evidence"]["status"] == "INCOMPLETE"
    assert [s["probe"] for s in result["trace"]] == ["telemetry_freshness", "witness"]
    assert result["required_evidence"]["decision_guards"]


def test_budget_insufficiency_is_not_a_healthy_or_supported_conclusion():
    result = run(CASES[0].observations, max_probes=2, max_cost_units=2)
    assert result["decision"] == "ABSTAIN"
    assert result["probe_cost_units"] <= 2
    assert result["required_evidence"]["unmet_probes"] == ["witness"]


def test_stale_telemetry_is_explicit_even_when_required_checks_return():
    result = run(
        {**CASES[0].observations, "telemetry_freshness": "STALE"},
        max_probes=3,
        max_cost_units=4,
    )
    assert result["decision"] == "ABSTAIN"
    assert (
        "STALE_OR_UNKNOWN_TELEMETRY" in result["required_evidence"]["decision_guards"]
    )


@pytest.mark.parametrize("budget", [-1, True, 1.5])
def test_malformed_budget_rejected_before_collecting(budget):
    reads = []
    with pytest.raises(ValueError):
        run_diagnostic_investigation(
            CASES,
            lambda name: reads.append(name),
            probe_specs=SPECS,
            max_cost_units=budget,
        )
    assert not reads


def test_fixed_runbook_keeps_existing_strategy_not_silently_optimized():
    result = run(
        CASES[0].observations, strategy="FIXED_RUNBOOK", max_probes=3, max_cost_units=4
    )
    assert result["strategy"] == "FIXED_RUNBOOK"
    assert result["decision"] == "PROPOSE"


def test_nonrequired_path_keeps_legacy_information_gain_selection():
    result = run_diagnostic_investigation(
        CASES,
        CASES[0].observations.get,
        probe_specs=SPECS,
        max_probes=1,
        max_cost_units=1,
    )
    assert result["decision"] == "PROPOSE"
    assert result["trace"][0]["probe"] == "cheap_hint"
    assert result["required_evidence"]["status"] == "NOT_REQUIRED"


@pytest.mark.parametrize(
    ("probe", "value"), [("deploy_version", "DRIFT"), ("concurrency_lock", "CONTENDED")]
)
def test_positive_health_does_not_clear_a_known_guard(probe, value):
    specs = {
        "health": ProbeSpec("health", 1, 1, ("OK",)),
        probe: ProbeSpec(probe, 1, 1, (value,)),
    }
    observations = {"health": "OK", probe: value}
    training = (
        DiagnosticTrainingCase(
            "healthy-looking",
            "guard",
            observations,
            "HEALTHY_NO_ACTION",
            "ABSTAIN",
            True,
        ),
    )
    result = run_diagnostic_investigation(
        training,
        observations.get,
        probe_specs=specs,
        required_probes=tuple(specs),
        max_probes=2,
        max_cost_units=2,
    )
    assert result["root_cause"] == "ABSTAIN"
    assert result["required_evidence"]["decision_guards"]
