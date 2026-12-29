import numpy as np
import pytest

from scripts.genesis3_power_grade import project, summarize


def sample(index, value="1", interpolated="0"):
    return [f"2026-01-01 00:00:{index:02}", str(index + 1), interpolated, *([value] * 5)]


def test_projection_masks_publisher_interpolation_without_seeing_labels():
    x = project([sample(0), sample(1, "999", "1"), sample(2, "3")], 3)
    assert x[:, 0].tolist() == [1, 1, 3]
    assert np.array_equal(x[:2], project([sample(0), sample(1, "8", "1")], 2))


@pytest.mark.parametrize("rows", [
    [sample(0)], [sample(0), sample(0)], [sample(0), sample(2)],
    [sample(0, "nan"), sample(1)], [sample(0), sample(1, "inf")],
    [sample(0, "42", "1"), sample(1)], [sample(0), sample(1, "0", "2")],
    [sample(0), sample(1), sample(2)],
])
def test_bad_grids_and_unobservable_initialization_are_rejected(rows):
    with pytest.raises(ValueError):
        project(rows, 2)


def test_starts_crossing_a_block_boundary_do_not_receive_second_credit():
    truth = np.array([0, 1, 1, 0, 1, 1, 1, 0], dtype=bool)
    scores = np.array([2, 2, 0, 0, 2, 0, 2, 0], dtype=float)
    row = summarize(truth, scores, scores > 1)
    assert (row["hits"], row["misses"], row["starts"]) == (1, 1, 3)
    assert row["outside"] == row["duplicates"] == 1
    assert row["strict_event_f1"] == .4
    with pytest.raises(ValueError):
        summarize(truth[:-1], scores, scores > 1)
