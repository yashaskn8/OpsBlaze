import numpy as np
import pytest

from backend.evaluation.login_review_queue import ClosedHourReview


def test_hard_cap_includes_abstentions_and_keeps_ties_together():
    queue = ClosedHourReview()
    w = np.zeros(2001)
    w[:3] = [4, 3, 3]
    cold = np.full(2001, -1.0)
    base, candidate = queue.decide(0, w, cold, complete=True)
    assert np.flatnonzero(base).tolist() == [0] and not candidate.any()
    w[0] = 5
    base, candidate = queue.decide(1, w, cold, complete=True)
    assert np.flatnonzero(candidate).tolist() == [0]
    assert np.flatnonzero(base).tolist() == [0]


def test_history_separates_strata_expires_and_never_duplicates_votes():
    q = ClosedHourReview()
    warm = np.full(1000, -1.0)
    cold = np.zeros(1000)
    q.decide(0, warm, cold, complete=True)
    cold[0] = 1
    base, candidate = q.decide(24, warm, cold, complete=True)
    assert not base.any() and candidate.sum() == 1
    warm[0] = 0.0
    _, candidate = q.decide(25, warm, cold, complete=True)
    assert not candidate.any()
    warm[0] = -1.0
    _, candidate = q.decide(51, warm, cold, complete=True)
    assert not candidate.any()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.5, 11])
def test_reject_bad_rank_before_mutating_queue(bad):
    q = ClosedHourReview()
    scores = np.zeros(1000)
    q.decide(2, scores, scores, complete=True)
    scores[0] = bad
    with pytest.raises(ValueError):
        q.decide(3, scores, scores, complete=True)
    scores[0] = 0
    q.decide(3, scores, scores, complete=True)
    with pytest.raises(ValueError):
        q.decide(3, scores, scores, complete=True)


def test_queues_permutation_invariant_and_small_hours_have_zero_quota():
    q1, q2 = ClosedHourReview(), ClosedHourReview()
    generator = np.random.default_rng(1234)
    for hour, size in enumerate([999, 1060, 2700, 5000]):
        w = generator.integers(-1, 6, size).astype(float)
        c = generator.uniform(0, 3, size)
        order = generator.permutation(size)
        first = q1.decide(hour, w, c, complete=True)
        other = q2.decide(hour, w[order], c[order], complete=True)
        for a, b in zip(first, other, strict=True):
            np.testing.assert_array_equal(a[order], b)
            assert a.sum() <= size // 1000


def test_incomplete_hour_abstains_and_does_not_supply_calibration_history():
    warm = np.zeros(2000)
    warm[0] = 2
    cold = np.full(2000, -1.0)
    queue = ClosedHourReview()
    for x in queue.decide(1, warm, cold, complete=False):
        assert not x.any()
    original = ClosedHourReview()
    assert (
        original.decide(
            1, warm, cold, complete=False, include_partial_archive_edges=True
        )[0].sum()
        == 1
    )
    assert not queue.decide(2, warm, cold, complete=True)[1].any()
    assert original.decide(2, warm, cold, complete=True)[1].sum() == 1
    with pytest.raises(ValueError):
        queue.decide(3, warm, cold, complete=1)
