"""An ambiguous attempt can identify a service only with complete agreement."""

import pytest

from backend.evaluation.exception_flow import Relation
from backend.evaluation.repeated_translation import (
    RepeatedFrame,
    attempt_markers,
    collapse_retries,
)


def test_retries_agree_only_within_one_complete_route():
    with pytest.raises(RuntimeError), RepeatedFrame.root() as parent:
        for key in (1, 2):
            with pytest.raises(ValueError), parent.watch(key):
                raise ValueError
        raise RuntimeError
    calls = {1: ("read", "parse"), 2: ("read", "parse")}
    assert collapse_retries(parent.relations, calls) == {
        1: Relation.LOCAL_PLAIN,
        2: Relation.LOCAL_PLAIN,
    }
    for mismatch in (
        {1: calls[1]},
        {**calls, 2: ("other", "parse")},
        {**calls, 2: ("read", "other")},
    ):
        assert collapse_retries(parent.relations, mismatch) == {
            1: Relation.RECOVERED,
            2: Relation.RECOVERED,
        }


def test_a_later_cleanup_and_a_direct_cause_do_not_become_alternatives():
    with pytest.raises(RuntimeError), RepeatedFrame.root() as parent:
        try:
            with pytest.raises(ValueError), parent.watch(1):
                raise ValueError
            raise RuntimeError from None
        finally:
            with pytest.raises(LookupError), parent.watch(2):
                raise LookupError
    assert parent.relations == {1: Relation.LOCAL_SUPPRESSED, 2: Relation.RECOVERED}
    assert collapse_retries(parent.relations, {}) == parent.relations


def test_two_failed_calls_are_not_retries_of_an_unrelated_validation():
    with pytest.raises(ValueError), RepeatedFrame.root() as parent:
        for key in (1, 2):
            with pytest.raises(LookupError), parent.watch(key):
                raise LookupError
        int("unrelated")
    assert parent.relations == dict.fromkeys((1, 2), Relation.RECOVERED)


def test_attempt_budget_precedes_grouping(monkeypatch):
    from backend.evaluation import repeated_translation

    monkeypatch.setattr(repeated_translation, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="budget"):
        attempt_markers([None, None])


def test_failed_attempt_followed_by_an_unmarked_alternative_is_not_total_failure():
    rows = [
        ("t", "1", "p", "s", "read", 1, 2, "ERROR"),
        ("t", "2", "p", "s", "read", 2, 2, "UNSET"),
        ("t", "3", "p", "s", "other", 2, 2, "ERROR"),
        ("t", "4", "q", "s", "read", 1, 2, "ERROR"),
        ("u", "1", "p", "s", "read", 1, 2, "ERROR"),
        ("u", "2", "p", "s", "read", 2, 2, "ERROR"),
    ]
    assert [r[7] for r in attempt_markers(rows)] == [
        "UNSET",
        "UNSET",
        "ERROR",
        "ERROR",
        "ERROR",
        "ERROR",
    ]
    assert rows[0][7] == "ERROR"
    with pytest.raises(ValueError):
        attempt_markers(rows + [(*rows[0][:-1], "UNSET")])
    with pytest.raises(ValueError):
        attempt_markers([(*rows[0][:-1], None)])
