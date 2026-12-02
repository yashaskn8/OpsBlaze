import pytest

from backend.evaluation.ml_quality import (
    apply_isotonic_calibration,
    apply_platt_scaling,
    apply_temperature_scaling,
    calibration_metrics,
    eligible,
    family_metrics,
    feature_diagnostics,
    fit_isotonic_calibration,
    fit_platt_scaling,
    fit_temperature_scaling,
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


def test_calibration_slope_intercept_and_recalibration_methods():
    # Sharp/overconfident logits where positive probability flips smoothly around score=0.5
    scores = [0.05, 0.12, 0.18, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85, 0.92, 0.97] * 4
    labels = [0, 0, 0, 0, 0, 1, 0, 1, 1, 1, 1, 1] * 4
    overconfident = [0.01 if s < 0.5 else 0.99 for s in scores]
    raw = calibration_metrics(labels, overconfident, n_bins=5)
    assert raw["calibration_slope"] is not None
    assert raw["calibration_intercept"] is not None
    assert calibration_metrics([0, 1], [0.5, 0.5])["calibration_slope"] is None

    temp = fit_temperature_scaling(overconfident, labels)
    assert temp > 1.0
    t_probs = apply_temperature_scaling(overconfident, temp)
    assert calibration_metrics(labels, t_probs, n_bins=5)["ece"] < raw["ece"]

    a, b = fit_platt_scaling(scores, labels)
    p_probs = apply_platt_scaling(scores, a, b)
    assert len(p_probs) == len(scores)
    assert all(p_probs[i] <= p_probs[i + 1] + 1e-12 for i in range(11))

    iso = fit_isotonic_calibration(scores, labels)
    i_probs = apply_isotonic_calibration([0.05, 0.25, 0.5, 0.75, 0.97], iso)
    assert all(i_probs[i] <= i_probs[i + 1] + 1e-12 for i in range(len(i_probs) - 1))
    assert calibration_metrics(labels, apply_isotonic_calibration(scores, iso), n_bins=5)["ece"] < 0.05

    # Explicit PAVA pool-adjacent-violators merge check (kills loop removal)
    pava = fit_isotonic_calibration([0.1, 0.2, 0.3, 0.4], [1, 0, 1, 0])
    assert pava["values"] == [pytest.approx(0.5), pytest.approx(0.5)]


def test_calibrators_validate_bad_inputs():
    with pytest.raises(ValueError):
        fit_temperature_scaling([], [])
    with pytest.raises(ValueError):
        apply_temperature_scaling([0.5], 0.0)
    with pytest.raises(ValueError):
        fit_platt_scaling([1.5], [1], scores_are_logits=False)
    with pytest.raises(ValueError):
        apply_platt_scaling([0.5], float("nan"), 0.0)
    with pytest.raises(ValueError):
        fit_isotonic_calibration([0.5], [2])
    with pytest.raises(ValueError):
        apply_isotonic_calibration([0.5], {"thresholds": [0.5], "values": []})
