"""Role 15 and independent role 12: read-only structured evidence contracts."""
import pytest

import backend.agentic_defense as control
from tests.test_data_protection_egress_context import NOW, access, analyze


def investigate(records):
    return control.AgenticDefenseControlPlane().investigate_omega_x(
        tenant="scope", investigation_id="inv-dlp-controls", events=[], until=NOW,
        data_observations=records, freshness_report={"checked": True},
        budget=control.ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=120),
    )


def dlp_verdict(report):
    recommendations = [rec for rec in report["recommendations"] if rec["action_type"] == "data_access_policy_review"]
    assert len(recommendations) == 1
    rec = recommendations[0]
    assert not rec["effect_authorized"] and rec["requires_independent_approval"]
    assert not report["effect_authorized"]
    return report["independent_verification"]["verdict"]


@pytest.mark.parametrize("authorized", [True, False])
def test_exact_redelivery_never_adds_evidence_or_confidence(authorized):
    row = access(authorized=authorized)
    once, first = analyze([], [row])
    repeated, second = analyze([], [row] * 4)
    assert repeated == once
    assert second.confidence == first.confidence
    assert second.counterevidence == first.counterevidence
    assert second.hypotheses == first.hypotheses


@pytest.mark.parametrize("reverse", [True, False])
def test_disputed_record_is_neither_support_nor_counterevidence(reverse):
    risky = access(authorized=False)
    approved = access()
    clean = risky.model_copy(update={"event_id": "independent"})
    disputed = [risky, approved, risky]
    report, out = analyze([], [*(reversed(disputed) if reverse else disputed), clean])
    assert report["records_evaluated"] == 1
    assert report["conflicting_reference_count"] == 1
    assert [finding["citations"] for finding in report["findings"]] == [["data:service:independent"]]
    assert not out.counterevidence and out.input_evidence_refs == ("data:service:independent",)
    assert "conflicting_data_access_reference" in out.missing_information


def test_noninjective_legacy_reference_abstains_in_both_roles():
    row = access(authorized=False)
    a = row.model_copy(update={"asset": "app:x", "event_id": "y"})
    b = row.model_copy(update={"asset": "app", "event_id": "x:y"})
    report, out = analyze([], [a, b])
    assert not report["findings"] and not out.input_evidence_refs
    assert out.execution_status == "abstained" and out.confidence == 0
    integrated = investigate([a, b])
    assert not any(r["action_type"] == "data_access_policy_review" for r in integrated["recommendations"])


@pytest.mark.parametrize("corruption", ["benign_primary", "misstated_signal", "wrong_subject", "inflated_rows"])
def test_verifier_checks_role_observation_against_independent_primary(corruption, monkeypatch):
    # Simulate one faulty analytical role, not a modified primary record. The
    # ordinary investigator still builds its roster from unchanged admitted input.
    genuine = control.analyze_data_protection
    def faulty(**kwargs):
        if corruption == "benign_primary":
            kwargs["data_observations"] = [access(authorized=False)]
        report, out = genuine(**kwargs)
        claim = dict(report["findings"][0])
        if corruption == "misstated_signal":
            claim["signals"] = [*claim["signals"], "unauthorized_internal_data_movement"]
        elif corruption == "wrong_subject":
            claim["dataset_id"] = "unrelated"
        elif corruption == "inflated_rows":
            claim["rows_accessed"] += 1
        report = {**report, "findings": [claim]}
        return report, out.model_copy(update={"observations": (claim,)})
    monkeypatch.setattr(control, "analyze_data_protection", faulty)
    report = investigate([access(authorized=(corruption == "benign_primary"))])
    assert dlp_verdict(report) == "REJECTED"
    assert report["independent_verification"]["invalid_citations"]


def test_structured_positive_retains_actual_non_authorizing_approval():
    result = investigate([access(authorized=False)])
    assert dlp_verdict(result) in ("APPROVED", "APPROVED_WITH_WARNINGS")
    assert not result["independent_verification"]["invalid_citations"]
