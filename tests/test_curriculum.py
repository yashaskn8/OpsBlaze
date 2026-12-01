import pytest

from backend.evaluation.curriculum import FAMILIES, generate, next_focus


def test_reproducible_disjoint_corpora():
    training = generate(1, "training", ("recoverable",))
    validation = generate(1, "validation")
    assert training == generate(1, "training", ("recoverable",))
    assert len(training) == 17
    assert len(validation) == 15
    assert not {case.case_id for case in training} & {case.case_id for case in validation}
    assert not {case.version for case in training} & {case.version for case in validation}
    assert not {case.case_id for case in training} & {case.case_id for case in generate(2, "training")}
    assert {case.family for case in validation} == set(FAMILIES)
    assert all(case.negative_control == (case.expected == "ABSTAIN") for case in training)


@pytest.mark.parametrize("generation,split,focus", [(0, "training", ()), (True, "training", ()),
    (1, "unknown", ()), (1, "validation", ("recoverable",)),
    (1, "training", ("unknown",)), (1, "training", ("recoverable", "recoverable"))])
def test_invalid_input(generation, split, focus):
    with pytest.raises(ValueError):
        generate(generation, split, focus)


def test_focus_only_from_review_only_reflection():
    reflection = {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
                  "curriculum": [{"family": "recoverable"}]}
    assert next_focus(reflection) == ("recoverable",)
    reflection["promotion_eligible"] = True
    with pytest.raises(ValueError):
        next_focus(reflection)
