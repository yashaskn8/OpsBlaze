import hashlib

import numpy as np
import pytest

from scripts.score_openrca_dev_predictions import operating_metrics, pinned
from scripts.score_smd_subspace_pairs import evaluate


def test_score_based_ap_is_not_the_binary_page_precision():
    truth = np.array([0, 0, 1, 1, 0, 0, 1, 1], bool)
    scores = np.array([0.5, 0.4, 0.9, 0.8, 0.2, 0.1, 0.7, 0.6])
    decisions = np.array([0, 1, 1, 0, 0, 0, 0, 1], bool)
    stats = evaluate(truth, scores, decisions)
    assert stats["average_precision"] == stats["roc_auc"] == 1.0
    assert stats["tp"] == 2 and stats["fp"] == 1 and stats["fn"] == 2
    assert stats["carried_in"] == 1 and stats["new_start_delays_samples"] == [1]
    assert stats["overlap_delays_samples"] == [0, 1]


def test_unanswered_top1_cannot_be_actionable_and_missing_ranks_count_against_denominator(
    tmp_path,
):
    data = [
        {"in_candidate_set": True, "x": {"rank": 1, "abstain": True}},
        {"in_candidate_set": False, "x": {"rank": None, "abstain": False}},
    ]
    out = operating_metrics(data, "x")
    assert (
        out["forced_top1"],
        out["actionable_top1"],
        out["answered"],
        out["mrr"],
    ) == (1, 0, 1, 0.5)
    p = tmp_path / "ranking"
    p.write_bytes(b"stable")
    dig = hashlib.sha256(b"stable").hexdigest()
    assert pinned(p, dig) == b"stable"
    p.write_bytes(b"rewritten")
    with pytest.raises(ValueError, match="identity"):
        pinned(p, dig)
