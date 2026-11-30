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
