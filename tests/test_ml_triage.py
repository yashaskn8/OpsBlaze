"""Offline ML harness tests. Synthetic examples only; not a quality benchmark."""
import copy

import pytest

from backend.evaluation.ml_triage import choose_threshold, evaluate, partition


def rows():
    records = []
    for split in ("train", "validation", "test"):
        for n in range(24):
            positive = n % 2 == 0
            records.append({
                "case_id": f"{split}-{n}",
                "family": f"{split}-family-{n // 6}",
                "split": split,
                "features": {
                    "target_available": True,
                    "unresolved_effects_on_target": int(not positive),
                    "disputed_outcomes_on_target": 0,
                    "probe_limit": 2,
                    "source_freshness": "FRESH" if positive else "EXPIRED",
                },
                "expected": "PROPOSE" if positive else "ABSTAIN",
            })
    return records


def test_reject_cross_split_family():
    data = rows()
    data[-1]["family"] = data[0]["family"]
    with pytest.raises(ValueError, match="family crosses"):
        partition(data)


def test_reject_duplicate_and_post_decision_feature():
    data = rows()
    duplicate = copy.deepcopy(data[0])
    with pytest.raises(ValueError, match="duplicate"):
        partition(data + [duplicate])
    data[0]["features"]["outcome"] = "VERIFIED"
    with pytest.raises(ValueError, match="unexpected feature"):
        partition(data)


def test_no_valid_threshold_abstains():
    assert choose_threshold([0, 1], [0.6, 0.6], minimum_support=1) is None


def test_train_and_evaluate_on_separate_splits():
    pytest.importorskip("sklearn")
    data = rows()
    result = evaluate(data)
    assert result["promotion_eligible"] is False
    assert result["split_counts"] == {"train": 24, "validation": 24, "test": 24}
    candidate = result["results"]["logistic_regression"]
    assert candidate["test"]["threshold"] == candidate["validation"]["threshold"]
    assert candidate["test"]["count"] == 24
    assert candidate["test"]["brier"] < result["results"]["class_prior"]["test"]["brier"]
    assert result["results"]["class_prior"]["test"]["coverage"] == 0
    # Invert test labels: threshold must remain identical, not tune to test.
    for row in data:
        if row["split"] == "test":
            row["expected"] = "ABSTAIN" if row["expected"] == "PROPOSE" else "PROPOSE"
    changed = evaluate(data)["results"]["logistic_regression"]
    assert changed["test"]["threshold"] == candidate["test"]["threshold"]
    assert changed["test"]["brier"] > candidate["test"]["brier"]


def test_threshold_matches_brute_force_with_ties():
    import random

    rng = random.Random(19)
    for _ in range(100):
        labels = [rng.randrange(2) for _ in range(80)]
        probabilities = [rng.randrange(11) / 10 for _ in labels]
        expected = None
        for threshold in sorted(set(probabilities)):
            selected = [y for y, p in zip(labels, probabilities) if p >= threshold]
            if len(selected) >= 5 and sum(selected) / len(selected) >= 0.6:
                expected = threshold
                break
        assert choose_threshold(labels, probabilities, minimum_precision=0.6) == expected


@pytest.mark.parametrize("labels,probabilities", [([0], []), ([2], [0.5]), ([1], [float("nan")]), ([1], [1.1])])
def test_threshold_rejects_invalid_predictions(labels, probabilities):
    with pytest.raises(ValueError):
        choose_threshold(labels, probabilities)


def test_guarded_model_never_proposes_on_ineligible_rows():
    data = rows()
    for row in data:
        if row["split"] == "test":
            row["features"]["target_available"] = False
    result = evaluate(data)
    guarded = result["results"]["guarded_logistic_regression"]
    assert guarded["validation"]["threshold"] is not None
    assert guarded["validation"]["threshold"] == guarded["test"]["threshold"]
    assert guarded["test"]["ineligible_rows"] == 24
    assert guarded["test"]["proposals_on_ineligible_rows"] == 0
    assert guarded["test"]["coverage"] == 0
    assert guarded["test"]["family_metrics"]["worst_observed_selective_risk"] is None
    assert guarded["test"]["family_metrics"]["families_without_proposals"] == 4


def test_guarded_threshold_abstains_when_validation_has_no_eligible_cases():
    data = rows()
    for row in data:
        if row["split"] == "validation":
            row["features"]["probe_limit"] = 1
    guarded = evaluate(data)["results"]["guarded_logistic_regression"]
    assert guarded["validation"]["threshold"] is None
    assert guarded["test"]["coverage"] == 0


def test_guarded_threshold_is_frozen_and_feature_overlap_is_reported():
    data = rows()
    result = evaluate(data)
    assert result["feature_diagnostics"]["rows_with_vector_seen_in_other_split"]["test"] == 24
    assert result["feature_diagnostics"]["vectors_with_conflicting_labels"] == 0
    for row in data:
        if row["split"] == "test":
            row["expected"] = "ABSTAIN" if row["expected"] == "PROPOSE" else "PROPOSE"
    changed = evaluate(data)
    assert changed["feature_diagnostics"]["vectors_with_conflicting_labels"] == 2
    assert changed["results"]["guarded_logistic_regression"]["test"]["threshold"] == result["results"]["guarded_logistic_regression"]["test"]["threshold"]


@pytest.mark.parametrize("feature,value", [
    ("source_freshness", "UNAVAILABLE"),
    ("probe_limit", 1_000_000),
    ("disputed_outcomes_on_target", 1),
])
def test_guarded_triage_rejects_training_support_shift(feature, value):
    data = rows()
    for row in data:
        if row["split"] == "test":
            row["features"][feature] = value
    result = evaluate(data)["results"]["guarded_logistic_regression"]
    assert result["test"]["coverage"] == 0
    assert result["test"]["outside_training_support"] == 24
    assert result["test"]["selective_risk"] is None
    assert result["validation"]["coverage"] == 0.5


def test_guarded_threshold_excludes_unseen_validation_categories():
    data = rows()
    for row in data:
        if row["split"] == "validation":
            row["features"]["source_freshness"] = "STALE"
    result = evaluate(data)["results"]["guarded_logistic_regression"]
    assert result["validation"]["threshold"] is None
    assert result["test"]["coverage"] == 0


def test_triage_reports_probability_and_decision_metrics_separately():
    results = evaluate(rows())["results"]
    prior = results["class_prior"]["test"]
    assert prior["ece"] == 0
    assert prior["selective_risk"] is None
    assert prior["f1"] == prior["false_positive_rate"] == 0
    guarded = results["guarded_logistic_regression"]["test"]
    assert guarded["f1"] == 1
    assert guarded["false_positive_rate"] == guarded["selective_risk"] == 0
    assert guarded["ece"] == results["logistic_regression"]["test"]["ece"]


def test_interaction_shift_preserves_marginals_but_loses_support():
    data = rows()
    for row in data:
        if row["split"] == "test":
            row["features"]["unresolved_effects_on_target"] ^= 1
    metrics = evaluate(data)["results"]["guarded_logistic_regression"]
    assert metrics["validation"]["joint_total_variation"] == 0
    assert metrics["test"]["joint_total_variation"] == 1
    assert metrics["test"]["outside_training_support"] == 24
    assert metrics["test"]["coverage"] == 0
