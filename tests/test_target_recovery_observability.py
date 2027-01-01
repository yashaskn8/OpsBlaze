"""Synthetic audit controls independent of the fitted warning models."""

import pytest

from scripts.target_recovery_observability import summarize


def row(day, value, *, failure=0, model="a"):
    return day, model, failure, value


def test_real_erasure_is_counted_once_across_origins_and_failure_repeats():
    v = 2**32
    sample = [
        row(0, v),
        row(1, v + 1),
        row(2, v + 1),
        row(3, v, failure=1),
        row(4, v, failure=1),
    ]
    counts = summarize([sample], days=7, boundary=3)
    assert counts["events"] == counts["eligible"] == 1
    assert counts["erased"] == counts["recent_erasure"] == 1
    assert counts["changed"] == 1


def test_only_pre_failure_in_epoch_consecutive_measurements_count():
    v = 2**32
    records = [
        [row(2, v), row(4, v + 1), row(5, v, failure=1)],
        [row(2, v), row(3, -1), row(4, v + 1), row(5, v, failure=1)],
        [row(2, v), row(3, v + 1, failure=1, model="b")],
        [row(0, v), row(5, v + 1, failure=1)],
        [row(4, v), row(5, v + 1, failure=1)],
        [row(6, v), row(7, v, failure=1)],
    ]
    counts = summarize(records, days=8, boundary=3)
    assert counts["events"] == 6
    assert counts["eligible"] == 3
    assert counts["no_observation_last3"] == counts["first_record_failure"] == 1
    assert counts["late_only"] == 1
    assert counts["changed"] == counts["recent_erasure"] == 0


def test_gap_between_issue_and_failure_does_not_erase_an_eligible_warning():
    records = [[row(1, 0), row(2, 9), row(5, 99, failure=1)]]
    counts = summarize(records, days=8, boundary=5)
    assert counts["changed"] == counts["eligible"] == 1
    assert counts["erased"] == 0


@pytest.mark.parametrize(
    "samples",
    [
        [row(1, 0), row(1, 9)],
        [row(2, 9.0)],
        [row(1, 0, failure=2)],
        [row(1, -2)],
        [row(1, 2**63)],
        [row(8, 0)],
    ],
)
def test_ambiguous_or_rounded_records_cannot_pass_source_checks(samples):
    with pytest.raises(ValueError):
        summarize([samples], days=8, boundary=3)
