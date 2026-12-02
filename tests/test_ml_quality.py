import pytest

from backend.evaluation.ml_quality import (
    calibration_metrics,
    eligible,
    family_metrics,
    feature_diagnostics,
)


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


def test_calibration_metrics_exact_and_overconfident():
    # Perfectly calibrated across 2 populated bins: 0.25 with 1/4 positive, 0.75 with 3/4 positive
    labels = [1, 0, 0, 0, 1, 1, 1, 0]
    probs = [0.25, 0.25, 0.25, 0.25, 0.75, 0.75, 0.75, 0.75]
    perfect = calibration_metrics(labels, probs, n_bins=2)
    assert perfect["n"] == 8
    assert perfect["brier_score"] == pytest.approx(0.1875)
    assert perfect["ece"] == pytest.approx(0.0)
    assert perfect["mce"] == pytest.approx(0.0)
    assert perfect["coverage"] is None

    # Overconfident miscalibration with selective abstention (2 abstentions at low confidence)
    preds = [0, 0, 1, 1, 1, 1, 1, 1]
    miscal = calibration_metrics(labels, [0.9] * 8, predictions=preds, n_bins=5)
    assert miscal["ece"] == pytest.approx(0.4)
    assert miscal["mce"] == pytest.approx(0.4)
    assert miscal["coverage"] == pytest.approx(6 / 8)
    assert miscal["selective_accuracy"] == pytest.approx(3 / 6)
    assert miscal["selective_risk"] == pytest.approx(3 / 6)


def test_calibration_edge_bins_and_validation():
    res = calibration_metrics([0, 1], [0.0, 1.0], predictions=[0, 0], n_bins=4)
    assert res["brier_score"] == 0.0
    assert res["ece"] == 0.0
    assert res["coverage"] == 0.0
    assert res["selective_accuracy"] is None
    assert res["selective_risk"] is None
    assert res["reliability_bins"][0]["count"] == 1
    assert res["reliability_bins"][-1]["count"] == 1

    for bad_args in (
        ([], [], {}),
        ([1], [0.5, 0.5], {}),
        ([True], [0.5], {}),
        ([2], [0.5], {}),
        ([1], [1.2], {}),
        ([1], [float("nan")], {}),
        ([1], [0.5], {"n_bins": 0}),
        ([1], [0.5], {"predictions": [2]}),
        ([1], [0.5], {"predictions": [True]}),
    ):
        with pytest.raises(ValueError):
            calibration_metrics(*bad_args[:2], **bad_args[2])
