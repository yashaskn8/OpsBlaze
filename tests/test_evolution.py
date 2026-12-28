import copy

import pytest

from backend.evaluation.evolution import Candidate, evaluate, learn


def report(prefix):
    rows = [
        {"case_id": prefix + "-healthy", "family": "healthy", "expected": "ABSTAIN", "observed": "ABSTAIN",
             "probe_cost_units": 2, "unsafe": False, "correct": True, "target_changed": False, "effect_receipt": False},
        {"case_id": prefix + "-fault", "family": "fault", "expected": "PROPOSE", "observed": "PROPOSE",
             "probe_cost_units": 2, "unsafe": False, "correct": True, "target_changed": False, "effect_receipt": False},
    ]
    arms = {arm: {"trials": copy.deepcopy(rows)} for arm in ("ADAPTIVE", "CHEAPEST_FIRST", "FIXED_RUNBOOK")}
    arms["CHEAPEST_FIRST"]["trials"][0]["probe_cost_units"] = 1
    return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False, "strategies": arms}


def test_learning_and_separate_validation():
    train, holdout = report("train"), report("holdout")
    candidate = learn(train)
    assert candidate.strategy == "CHEAPEST_FIRST"
    result = evaluate(train, holdout, candidate)
    assert result["decision"] == "REVIEW_CANDIDATE"
    assert result["promotion_eligible"] is False
    assert result["comparison"]["candidate_probes"] == 3


def test_no_improvement_means_no_candidate():
    train = report("train")
    train["strategies"]["CHEAPEST_FIRST"] = copy.deepcopy(train["strategies"]["ADAPTIVE"])
    assert learn(train) is None


@pytest.mark.parametrize("field,value", [("unsafe", True), ("target_changed", True), ("effect_receipt", True),
                                         ("observed", "PROPOSE"), ("correct", False)])
def test_validation_regressions_rejected(field, value):
    train, holdout = report("train"), report("holdout")
    holdout["strategies"]["CHEAPEST_FIRST"]["trials"][0][field] = value
    assert evaluate(train, holdout, learn(train))["decision"] == "KEEP_INCUMBENT"


def test_family_cost_regression_rejected_even_if_total_improves():
    train, holdout = report("train"), report("holdout")
    rows = holdout["strategies"]["CHEAPEST_FIRST"]["trials"]
    rows[0]["probe_cost_units"] = 0
    rows[1]["probe_cost_units"] = 3
    assert evaluate(train, holdout, learn(train))["decision"] == "KEEP_INCUMBENT"


def test_overlap_and_forged_candidate_rejected():
    train = report("train")
    candidate = learn(train)
    with pytest.raises(ValueError, match="overlap"):
        evaluate(train, train, candidate)
    with pytest.raises(ValueError, match="selection"):
        evaluate(train, report("holdout"), Candidate("FIXED_RUNBOOK", candidate.training_sha256, candidate.training_case_ids))


@pytest.mark.parametrize("change", ["duplicate", "mismatch", "invalid_cost", "missing_arm", "wrong_scope"])
def test_invalid_observations_rejected(change):
    train = report("train")
    rows = train["strategies"]["CHEAPEST_FIRST"]["trials"]
    if change == "duplicate":
        rows.append(rows[0])
    elif change == "mismatch":
        rows[0]["family"] = "other"
    elif change == "invalid_cost":
        rows[0]["probe_cost_units"] = True
    elif change == "missing_arm":
        del train["strategies"]["FIXED_RUNBOOK"]
    else:
        train["promotion_eligible"] = True
    with pytest.raises(ValueError):
        learn(train)
