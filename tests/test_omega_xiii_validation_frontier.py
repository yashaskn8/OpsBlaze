"""Parity with the historical inclusive-boundary / first-F1-tie validation policy."""
import numpy as np
import pytest
from sklearn.metrics import precision_recall_curve

from backend.telemetry_intelligence import select_threshold_on_val


def reference(labels, scores, floor, cap):
    precision, recall, th = precision_recall_curve(labels,scores)
    f1 = [2*p*r/max(1e-9,p+r) for p,r in zip(precision[:-1],recall[:-1])]
    if not len(th):
        return .5
    negatives = [s for y,s in zip(labels,scores) if y==0]
    for enforce_cap, enforce_floor in [(True,True),(False,True),(False,False)]:
        usable = [i for i,v in enumerate(th) if (not enforce_floor or recall[i]>=floor)
                  and (not enforce_cap or sum(x>=v for x in negatives)/max(1,len(negatives))<=cap)]
        if usable:
            return th[max(usable,key=f1.__getitem__)]


@pytest.mark.parametrize("floor,cap",[(0.0,1.0),(.9,0.0),(1.0,.1),(1.1,0.0),(.95,.015)])
def test_threshold_results_match_legacy_on_repeated_scores_fallbacks_and_ties(floor,cap):
    rng=np.random.default_rng(29)
    for n in [4,7,25,110]:
        labels=rng.integers(0,2,size=n)
        labels[:2]=[0,1]
        s=rng.integers(-5,7,size=n)/3
        assert select_threshold_on_val(labels.tolist(),s.tolist(),min_recall=floor,max_fpr=cap) == reference(labels,s,floor,cap)
