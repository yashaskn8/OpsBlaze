import asyncio
from copy import deepcopy

import pytest

from backend.evaluation.curriculum import generate
from backend.evaluation.generation_sequence import run_sequence


def synthetic(generation, split, focus):
    rows = [{"case_id": c.case_id, "family": c.family, "expected": c.expected, "observed": c.expected,
                 "probe_cost_units": 2, "unsafe": False, "correct": True, "target_changed": False,
                 "effect_receipt": False} for c in generate(generation, split, focus)]
    strategies = {arm: {"trials": deepcopy(rows)} for arm in ("ADAPTIVE", "CHEAPEST_FIRST", "FIXED_RUNBOOK")}
    return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False, "strategies": strategies}


def test_sequence_focus_comes_from_training_not_validation():
    calls = []

    async def compare(generation, split, focus):
        calls.append((generation, split, focus))
        report = synthetic(generation, split, focus)
        if split == "training" and generation == 1:
            report["strategies"]["ADAPTIVE"]["trials"][0]["observed"] = "ABSTAIN"
        if split == "validation":
            report["strategies"]["ADAPTIVE"]["trials"][-1]["correct"] = False
        return report

    result = asyncio.run(run_sequence(compare, 1))
    assert calls == [(1, "training", ()), (1, "validation", ()),
                     (2, "training", ("recoverable",)), (2, "validation", ())]
    assert result["cross_generation_generalization"] == "UNVERIFIED"
    assert result["promotion_eligible"] is False
    assert len(result["generations"]) == 2
    assert result["generations"][0]["decision"] == "REVIEW_CANDIDATE"
    assert result["generations"][1]["validation_baseline"]["correct"] == 14


def test_rejects_wrong_corpus_and_bounds():
    async def compare(generation, split, focus):
        return synthetic(generation + 1, split, focus)

    with pytest.raises(ValueError, match="generated corpus"):
        asyncio.run(run_sequence(compare, 1))
    with pytest.raises(ValueError):
        asyncio.run(run_sequence(compare, 1, count=0))
