import pytest

from backend.evaluation.ml_quality import eligible, family_metrics, feature_diagnostics


def row(family, expected="PROPOSE", **features):
    return {"family": family, "expected": expected, "features": {
        "target_available": True, "unresolved_effects_on_target": 0, "probe_limit": 2, **features}}


def test_feature_overlap_is_reported_without_claiming_leakage():
    splits = {"train": [row("a"), row("a")], "validation": [row("b", "ABSTAIN")],
              "test": [row("c", probe_limit=3)]}
    result = feature_diagnostics(splits)
    assert result == {"unique_vectors": {"train": 1, "validation": 1, "test": 1},
                      "rows_with_vector_seen_in_other_split": {"train": 2, "validation": 1, "test": 0},
                      "vectors_with_conflicting_labels": 1}


@pytest.mark.parametrize("changes", [{"target_available": False}, {"unresolved_effects_on_target": 1},
                                     {"probe_limit": 0}, {"probe_limit": 1}])
def test_necessary_route_conditions(changes):
    assert not eligible(row("a", **changes)["features"])


def test_eligible_route_conditions_do_not_require_extra_assumptions():
    assert eligible(row("a")["features"])


def test_family_failure_not_hidden_by_overall_accuracy():
    rows = [row("large")] * 100 + [row("small"), row("abstained")]
    labels = [1] * 100 + [0, 0]
    predictions = [1] * 101 + [0]
    result = family_metrics(rows, labels, predictions)
    assert result["worst_observed_selective_risk"] == 1
    assert result["families_without_proposals"] == 1
    assert result["macro_accuracy"] == pytest.approx(2 / 3)
    assert result["by_family"]["small"]["false_proposals"] == 1
    assert result["by_family"]["abstained"]["selective_risk"] is None


def test_total_abstention_does_not_claim_zero_selective_risk():
    result = family_metrics([row("a")], [1], [0])
    assert result["worst_observed_selective_risk"] is None
    assert result["macro_coverage"] == 0


def test_mismatched_and_empty_family_measurements_rejected():
    with pytest.raises(ValueError):
        family_metrics([row("a")], [], [])
    with pytest.raises(ValueError):
        family_metrics([], [], [])
