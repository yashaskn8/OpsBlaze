"""Tests for P1 multi-signal adaptive intelligence and context-sensitive memory ablation."""

import pytest

from backend.evaluation.adaptive_corpus import (
    evaluate_adaptive_strategy_corpus,
    run_context_sensitive_memory_ablation,
)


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
