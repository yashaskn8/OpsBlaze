"""Permutation-invariant ACE accounting, not a predictor training test."""
from fractions import Fraction
import random
import numpy as np
import pytest
from backend.investigator.calibration import compute_calibration_metrics


def _rank_overlap_oracle(probs, labels, bins):
    n = len(probs); size = max(1, n // bins)
    intervals = []; offset = 0
    for score in sorted(set(probs)):
        tied = [y for p, y in zip(probs, labels, strict=True) if p == score]
        intervals.append((offset, offset + len(tied), Fraction(score), Fraction(sum(tied), len(tied))))
        offset += len(tied)
    error = Fraction(0)
    for start in range(0, n, size):
        end = min(n, start + size); expected = observed = Fraction(0)
        for low, high, score, mean in intervals:
            overlap = max(0, min(high, end) - max(low, start))
            expected += score * overlap; observed += mean * overlap
        error += abs(observed - expected)
    return round(float(error / n), 5)


def test_disclosed_constant_score_group_is_order_invariant():
    probs = [.125] * 18
    orders = [[1,1,0,0,0,0]*3,[1]*6+[0]*12,[0]*12+[1]*6]
    out = [compute_calibration_metrics(probs, labels, n_bins=3) for labels in orders]
    assert all(result['ace'] == result['ece'] == .20833 for result in out)
    assert len({result['brier'] for result in out}) == 1


def test_tied_rank_bins_match_independent_rational_overlap_oracle():
    rng = random.Random(20270102)
    for _ in range(80):
        n = rng.randint(2, 72); bins = rng.randint(1, min(15,n+3))
        rows = [(rng.choice((.03125,.125,.25,.375,.5,.625,.75,.875,.96875)),rng.randrange(2)) for _ in range(n)]
        p,y = zip(*rows,strict=True); expected = _rank_overlap_oracle(p,y,bins)
        for _ in range(5):
            rng.shuffle(rows); p,y = zip(*rows,strict=True)
            assert compute_calibration_metrics(p,y,n_bins=bins)['ace'] == expected


def test_distinct_score_arithmetic_unchanged():
    probs = [.25,.125,.875,.375,.625,.75,.5]; labels = [0,1,1,0,0,1,1]
    order = sorted(range(len(probs)), key=lambda i: probs[i]); bins = 3; size = max(1,len(probs)//bins)
    original = 0.0
    for start in range(0,len(probs),size):
        indices=order[start:start+size]
        original += len(indices)/len(probs)*abs(sum(labels[i] for i in indices)/len(indices)-sum(probs[i] for i in indices)/len(indices))
    assert compute_calibration_metrics(probs,labels,n_bins=bins)['ace'] == round(original,5)


@pytest.mark.parametrize('bins',[0,-1,1.5,True,np.bool_(False)])
def test_invalid_bin_count_explicitly_rejected(bins):
    with pytest.raises(ValueError,match='positive integer'):
        compute_calibration_metrics([.25,.75],[0,1],n_bins=bins)

