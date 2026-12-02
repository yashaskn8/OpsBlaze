import pytest

from backend.evaluation.diagnostic_learning import (
    SIGNALS,
    Case,
    compare,
    corpus,
    fit,
    investigate,
)


def test_learned_probe_selection_on_separate_developer_cases():
    result = compare(1)
    assert result["nonregression"] is True
    assert result["promotion_eligible"] is False
    assert result["summary"]["adaptive"]["correct"] == 20
    assert result["summary"]["fixed"]["correct"] == 20
    assert result["summary"]["adaptive"]["incorrect_nonabstentions"] == 0
    assert result["summary"]["adaptive"]["probes"] < result["summary"]["fixed"]["probes"]
    assert result["generalization"] == "UNVERIFIED"


def test_unknown_and_contradictory_training_abstain():
    model = fit(corpus(1, "training"))
    values = dict.fromkeys(SIGNALS, "UNKNOWN")
    assert investigate(model, values.__getitem__)["diagnosis"] == "ABSTAIN"
    ambiguous = tuple(Case(str(i), ("OK",) * 4, label)
                      for i, label in enumerate(["HEALTHY"] * 3 + ["DATABASE"] * 3))
    assert investigate(fit(ambiguous), dict.fromkeys(SIGNALS, "OK").__getitem__)["diagnosis"] == "ABSTAIN"


def test_duplicate_training_rejected():
    case = Case("same", ("OK",) * 4, "HEALTHY")
    with pytest.raises(ValueError):
        fit((case, case))
