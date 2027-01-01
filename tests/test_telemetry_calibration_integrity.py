"""Numerical overflow and confidence-tie/data-admission regression controls."""
from itertools import permutations,product
import math
from statistics import median

import numpy as np
import pytest

from backend.evaluation.telemetry_benchmark import (
    MetricScoreOverflow, rank_dependency_services,rank_services,service_scores,
)
from backend.timeseries_intelligence import (
    _selective_risk_summary,evaluate_calibration_and_conformal,expected_calibration_error,
)


@pytest.mark.parametrize('values',[
    [-1.5e308,1.5e308,-1.5e308,1.5e308,1e308,1e308,1e308],
    [1.5e308]*4+[1e308]*3,
    [-1e308]*4+[1e308]*3,
])
def test_finite_input_undefined_service_score_not_zero(values):
    options=dict(onset=4,window=4,horizon=3)
    with pytest.raises(MetricScoreOverflow):service_scores({'x':values},**options)
    with pytest.raises(MetricScoreOverflow):rank_services({'x':values},**options)
    with pytest.raises(MetricScoreOverflow):rank_dependency_services({'x':values},[],**options)


def test_ordinary_ranking_values_preserved():
    rng=np.random.default_rng(35050)
    for _ in range(120):
        v=rng.integers(-40,40,size=10).tolist();pre=v[:6]
        center=median(pre);scale=max(1.4826*median(abs(x-center) for x in pre),1e-6)
        expected=max(abs(x-center)/scale for x in v[6:])
        assert service_scores({'a':v},onset=6,window=6,horizon=4)=={'a':expected}


BAD=[([],[]),([1],[float('nan')]),([1],[float('inf')]),([0],[-1]),([1],[2]),
     ([.5],[.9]),([2],[.9]),([1,0],[.4]),([1],[[.4]]),([1],['.4']),(['1'],[.4])]


@pytest.mark.parametrize('y,p',BAD)
def test_calibration_rejects_invalid_observations(y,p):
    with pytest.raises(ValueError):expected_calibration_error(y,p)
    with pytest.raises(ValueError):evaluate_calibration_and_conformal([0,0,1,1],[.1,.2,.8,.9],y,p)
    with pytest.raises(ValueError):evaluate_calibration_and_conformal(y,p,[0,1],[.1,.9])


def test_ece_mass_complete_and_valid_bin_count():
    e,bins=expected_calibration_error([0,1,0,1],[0.,.4,.4,1.])
    assert e==.05 and sum(b['count'] for b in bins)==4
    for q in (0,-1,1.5,True,10_001):
        with pytest.raises(ValueError):expected_calibration_error([0],[0.],q)


def test_tied_public_metrics_independent_of_observation_order():
    yv=[0,0,1,1];sv=[.1,.2,.8,.9]
    a=evaluate_calibration_and_conformal(yv,sv,[1,0],[.8,.8])['selective_prediction']
    b=evaluate_calibration_and_conformal(yv,sv,[0,1],[.8,.8])['selective_prediction']
    assert a==b
    assert a['selective_accuracy_at_85pct_coverage']==.5
    assert a['abstention_rate_at_85pct_coverage']==.5
    assert a['aurc']==.25


def brute(conf,errs):
    n=len(conf); orders=[]
    groups=[tuple(i for i,x in enumerate(conf) if x==c) for c in sorted(set(conf),reverse=True)]
    for parts in product(*(tuple(permutations(g)) for g in groups)):
        ordering=tuple(i for part in parts for i in part)
        orders.append([sum(errs[i] for i in ordering[:k])/k for k in range(1,n+1)])
    risks=np.mean(orders,axis=0); k=max(1,85*n//100)
    # Independent trapezoid: all steps have width 1/n.
    auc=sum((r+s)/2/n for r,s in zip(risks,risks[1:]))
    return auc,1-risks[k-1],(n-k)/n


def test_expected_prefix_matches_exhaustive_tie_orders():
    rng=np.random.default_rng(35051)
    for n in range(1,7):
        for _ in range(22):
            conf=rng.integers(0,3,n).astype(float);errs=rng.integers(0,2,n).astype(float)
            expected=brute(conf.tolist(),errs.tolist())
            actual=_selective_risk_summary(conf,errs)
            assert all(math.isclose(x,y,abs_tol=0.000050000001) for x,y in zip(expected,actual,strict=True))
            p=rng.permutation(n)
            assert _selective_risk_summary(conf[p],errs[p])==actual


def test_untied_metric_parity_and_actual_small_population_abstention():
    rng=np.random.default_rng(35)
    for n in range(1,240):
        conf=rng.permutation(n).astype(float);errs=rng.integers(0,2,n).astype(float)
        order=np.argsort(-conf);old=errs[order]
        risks=[np.mean(old[:k]) for k in range(1,n+1)]
        k=max(1,85*n//100)
        a,acc,abst=_selective_risk_summary(conf,errs)
        assert a==pytest.approx(float(np.trapezoid(risks,np.arange(1,n+1)/n)),abs=0.000050000001)
        assert acc==pytest.approx(1-float(np.mean(old[:k])),abs=0.000050000001)
        assert abst==round((n-k)/n,4)
