"""The independent evaluator may not convert unsupported outputs into correct negatives."""

import hashlib

import pytest

from scripts.evaluate_shared_rank_fusion import enrich, pairwise, weighted
from scripts.project_uci_dual_forecast import flatten
from scripts.score_collective_runtime_matrix import (
    operating,
    read_wire_pair,
    review_decision,
)
from scripts.score_uci_dual_forecasts import keyed, raw


def rby(outcomes, independent=False):
    return {
        "collective_review": {
            "assets": [{"outcome": k, "effect_authorized": False} for k in outcomes],
            "independence_proven": independent,
            "effect_authorized": False,
        }
    }


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], None),
        (["unknown"], None),
        (["operational_anomaly", "review_required"], None),
        (["contradicted"], None),
        (["insufficient_evidence"], None),
        (["operational_anomaly"], False),
        (["suspicious_security_observation", "unknown"], True),
    ],
)
def test_selective_readout_keeps_unsupported_cases_undecided(states, expected):
    assert review_decision(rby(states)) is expected


def test_stated_independence_and_unknown_new_class_cannot_implicitly_pass():
    with pytest.raises(ValueError):
        review_decision(rby([], True))
    with pytest.raises(ValueError):
        review_decision(rby(["future_category"]))


def test_unanswered_records_remain_in_denominator_and_are_not_true_negatives():
    out = operating(
        {"a": True, "b": None, "c": None}, {"a": True, "b": True, "c": False}
    )
    assert (
        out["coverage"],
        out["tn"],
        out["unknown_positive"],
        out["unknown_negative"],
    ) == (1 / 3, 0, 1, 1)
    assert (
        out["conditional_accuracy"] == 1 and out["correct_per_all_incidents"] == 1 / 3
    )
    with pytest.raises(ValueError):
        operating({"a": True}, {"b": False})


def test_reciprocal_rank_aggregation_rejects_foreign_or_duplicate_rank_entities():
    with pytest.raises(ValueError):
        weighted([[([1, 1], False)]], {1}, unique=True)
    with pytest.raises(ValueError):
        weighted([[([1, 2], False)]], {1}, unique=True)


def test_identical_ranking_does_not_create_another_family_vote_or_strong_quorum():
    a = {"ranking": ["a", "b"], "abstain": False}
    b = {"ranking": ["b", "a"], "abstain": True}
    data = {
        "case_id": "public1",
        "inject_time": 1.0,
        "candidates": ["a", "b"],
        "methods": {"v4": a, "v5": b, "published_baro": b, "guarded_baro_v4": a},
    }
    rr = enrich(data)["methods"]
    assert rr["rrf_balanced"] == rr["rrf_balanced_clone_v4"]
    assert rr["rrf_balanced"]["abstain"] is True
    assert sum(pairwise([1, 2], [2, 1])[k] for k in ("wins", "reversals")) == 2


@pytest.mark.parametrize(
    ("values", "expect"),
    [([], None), (["2", "2.0"], 2), (["1", "2"], None), (["", None, "2.1"], 2.1)],
)
def test_duplicate_time_slots_require_finite_consensus(values, expect):
    assert flatten(values) == expect


def test_unpinned_or_duplicate_forecast_rows_cannot_enter_truth_matching(tmp_path):
    b = b'{"k":"same"}\n{"k":"same"}\n'
    with pytest.raises(ValueError):
        keyed(b, ("k",))
    p = tmp_path / "rows"
    p.write_bytes(b)
    with pytest.raises(ValueError):
        raw(p, "0" * 64)


def test_wire_receipts_cannot_be_substituted_reordered_or_implicitly_trusted(tmp_path):
    pair = tuple(tmp_path / name for name in ("incumbent", "candidate"))
    raw = (b'{"tag":"incumbent"}', b'{"tag":"candidate"}')
    for p, b in zip(pair, raw, strict=True):
        p.write_bytes(b)
    pins = tuple(hashlib.sha256(b).hexdigest() for b in raw)
    assert read_wire_pair(pair, pins) == ({"tag": "incumbent"}, {"tag": "candidate"})
    for wrong in (None, pins[::-1], pins[:1]):
        with pytest.raises(ValueError):
            read_wire_pair(pair, wrong)
    with pytest.raises(ValueError):
        read_wire_pair(None, pins)
    pair[1].write_bytes(raw[0])
    with pytest.raises(ValueError):
        read_wire_pair(pair, pins)
    assert read_wire_pair() is None
