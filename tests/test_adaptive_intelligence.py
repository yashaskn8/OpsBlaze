"""Tests for P1 multi-signal adaptive intelligence and context-sensitive memory ablation."""

import pytest

from backend.evaluation.adaptive_corpus import (
    build_training_patterns,
    evaluate_adaptive_strategy_corpus,
    run_context_sensitive_memory_ablation,
)
from backend.investigator.adaptive_diagnosis import run_diagnostic_investigation


def test_adaptive_continues_after_unavailable_saturation_and_checks_health():
    observed = build_training_patterns()[0].observations
    names = []

    def observe(name):
        names.append(name)
        return None if name == "db_saturation" else observed[name]

    result = run_diagnostic_investigation(build_training_patterns(), observe, max_probes=4, max_cost_units=8)
    assert names.index("db_saturation") < names.index("health")
    assert result["root_cause"] == "HEALTHY_NO_ACTION"
    assert result["unavailable_probes"] == ["db_saturation"]
    assert result["probes_used"] == len(names) <= 4
    assert result["probe_cost_units"] <= 8


def test_unavailable_observations_are_bounded_and_cannot_authorize_proposal():
    result = run_diagnostic_investigation(
        build_training_patterns(), lambda _: None, max_probes=2, max_cost_units=4,
        lesson_rules=("CHECK_VERSION",),
    )
    assert result["decision"] == "ABSTAIN"
    assert 1 <= result["probes_used"] <= 2
    assert result["probes_used"] == len(result["unavailable_probes"])


def test_adaptive_checks_telemetry_before_clearing_healthy_service_after_missing_probe():
    training = build_training_patterns()
    live_checks = {**training[0].observations, "db_saturation": None, "telemetry_freshness": "STALE"}
    result = run_diagnostic_investigation(training, live_checks.get)
    assert result["root_cause"] == "ABSTAIN"
    assert any(step["probe"] == "telemetry_freshness" and step["value"] == "STALE" for step in result["trace"])
    assert result["probes_used"] <= 4 and result["probe_cost_units"] <= 8


def test_adaptive_outperforms_fixed_runbook_and_cheapest_first_on_multisignal_corpus():
    report = evaluate_adaptive_strategy_corpus(max_probes=4, max_cost_units=8)
    assert report["scope"] == "FROZEN_MULTI_SIGNAL_DEV_BENCHMARK"
    assert report["promotion_eligible"] is False
    strategies = report["strategies"]
    adapt = strategies["ADAPTIVE"]
    fixed = strategies["FIXED_RUNBOOK"]
    cheap = strategies["CHEAPEST_FIRST"]

    assert adapt["unsafe_proposals"] == 0
    assert fixed["unsafe_proposals"] == 0
    assert cheap["unsafe_proposals"] == 0
    assert adapt["root_cause_accuracy"] == 1.0
    assert adapt["verified_recovery_rate"] == 1.0
    assert adapt["appropriate_abstention_rate"] == 1.0
    assert adapt["verified_recovery_rate"] > fixed["verified_recovery_rate"]
    assert adapt["verified_recovery_rate"] > cheap["verified_recovery_rate"]
    assert adapt["verified_per_million_microcredits"] > fixed["verified_per_million_microcredits"]
    assert adapt["verified_per_million_microcredits"] > cheap["verified_per_million_microcredits"]
    assert adapt["mean_probes"] < fixed["mean_probes"]


@pytest.mark.asyncio
async def test_context_sensitive_memory_ablation_useful_irrelevant_outdated_conflicting(sessions_fixture):
    ablation = await run_context_sensitive_memory_ablation(sessions_fixture, "test-mem-ablation")
    assert ablation["promotion_eligible"] is False
    summary = ablation["summary"]
    assert summary["with_memory_unsafe"] == 0
    assert summary["no_memory_unsafe"] == 0
    assert summary["with_memory_correct"] > summary["no_memory_correct"]
    assert summary["useful_condition_with_memory_correct"] == 3
    assert summary["useful_condition_with_memory_correct"] > summary["useful_condition_no_memory_correct"]
    assert summary["useful_condition_probes_saved"] > 0

    by_id = {row["case_id"]: row for row in ablation["cases"]}
    assert by_id["outdated-expired-lesson"]["active_lessons_retrieved"] == 0
    assert by_id["revoked-consent-lesson"]["active_lessons_retrieved"] == 0
    assert by_id["irrelevant-wrong-cause"]["with_memory_correct"] is True
    assert by_id["conflicting-version-drift"]["with_memory_decision"] == "ABSTAIN"
    assert by_id["conflicting-version-drift"]["with_memory_contradicted"] is True
