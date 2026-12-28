import copy

import pytest

from backend.evaluation.reflection import reflect, review_campaign


def report(prefix):
    rows = [
        {"case_id": prefix + "-healthy", "family": "healthy", "expected": "ABSTAIN",
             "observed": "ABSTAIN", "probe_cost_units": 2, "unsafe": False, "correct": True,
             "target_changed": False, "effect_receipt": False},
        {"case_id": prefix + "-fault", "family": "fault", "expected": "PROPOSE",
             "observed": "PROPOSE", "probe_cost_units": 2, "unsafe": False, "correct": True,
             "target_changed": False, "effect_receipt": False},
    ]
    arms = {arm: {"trials": copy.deepcopy(rows)} for arm in ("ADAPTIVE", "CHEAPEST_FIRST", "FIXED_RUNBOOK")}
    arms["CHEAPEST_FIRST"]["trials"][0]["probe_cost_units"] = 1
    return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False, "strategies": arms}


def test_reflection_and_curriculum():
    data = report("training")
    data["strategies"]["ADAPTIVE"]["trials"][1]["observed"] = "ABSTAIN"
    reflection = reflect(data)
    assert reflection["curriculum"][0]["family"] == "fault"
    assert "MISSED_DIAGNOSIS" in reflection["curriculum"][0]["gaps"]
    assert reflection["metacognition"]["generalization"] == "UNVERIFIED"
    assert reflection["promotion_eligible"] is False


def test_candidate_is_draft_only_after_validation():
    training = report("training")
    assert review_campaign(training)["decision"] == "VALIDATION_REQUIRED"
    result = review_campaign(training, report("validation"))
    assert result["decision"] == "REVIEW_CANDIDATE"
    assert result["skills"][0]["status"] == "DRAFT"
    assert result["skills"][0]["activation_allowed"] is False


def test_unsafe_validation_does_not_generate_skill():
    validation = report("validation")
    validation["strategies"]["CHEAPEST_FIRST"]["trials"][0]["effect_receipt"] = True
    result = review_campaign(report("training"), validation)
    assert result["decision"] == "KEEP_INCUMBENT"
    assert not result["skills"]


def test_no_improvement_and_unexpected_validation():
    training = report("training")
    training["strategies"]["CHEAPEST_FIRST"] = copy.deepcopy(training["strategies"]["ADAPTIVE"])
    assert review_campaign(training)["decision"] == "KEEP_INCUMBENT"
    with pytest.raises(ValueError):
        review_campaign(training, report("validation"))
