import hashlib

import pytest

from scripts.score_ett_forecast_pairs import interval_loss, pinned_jsonl, score


def test_winkler_interior_and_symmetric_noncoverage():
    assert interval_loss(3, 1, 4) == (3, True, 3)
    assert interval_loss(-1, 1, 4) == (43, False, 3)
    assert interval_loss(6, 1, 4) == (43, False, 3)
    with pytest.raises(ValueError):
        interval_loss(6, 4, 1)


def test_missing_rows_and_rewritten_predictions_fail_before_reading_outcomes(tmp_path):
    path = tmp_path / "p"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="unfrozen"):
        pinned_jsonl(path, "0" * 64)
    preds = pinned_jsonl(path, hashlib.sha256(b"").hexdigest())
    with pytest.raises(ValueError, match="population"):
        score(tmp_path / "no_truth_available", {"incumbent": preds, "candidate": preds})
