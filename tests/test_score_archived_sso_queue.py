import pytest

from scripts.score_archived_sso_queue import parse_label, wilson


def test_labels_do_not_use_string_truthiness():
    assert parse_label("FALSE") is False
    assert parse_label("true") is True
    for unknown in (None, "", "0", 1):
        with pytest.raises(ValueError):
            parse_label(unknown)


def test_zero_event_uncertainty_is_not_zero_width():
    lo, hi = wilson(0, 9)
    assert abs(lo) < 1e-12 and 0.29 < hi < 0.31
    assert wilson(0, 0) is None
