"""Accepted finite Real parameters use one canonical working precision."""
from fractions import Fraction

import numpy as np
import pytest

from backend.evaluation.normal_subspace import MultivariateQuadDetector, NormalSubspace
from backend.timeseries_intelligence import (
    CausalMultiScaleEWMAState,
    HysteresisAlertGate,
    multiscale_ewma_stream_scores,
    seasonal_median_ewma_stream_scores,
)


@pytest.fixture
def series():
    t=np.arange(700)
    x=3.+np.sin(t/9.)
    x[400:410]+=5.
    return x


@pytest.mark.parametrize("parameters", [
    (np.float32(.35),np.float32(.65),np.float32(12.)),
    (Fraction(1,3),Fraction(2,3),Fraction(12)),
])
def test_multiscale_state_batch_match_for_supported_reals(series,parameters):
    kwargs=dict(zip(("alpha","long_weight","cap"),parameters,strict=True))
    state=CausalMultiScaleEWMAState(**kwargs)
    baseline=np.array([state.update(v) for v in series])
    actual=multiscale_ewma_stream_scores(series.tolist(),**kwargs)
    np.testing.assert_allclose(actual,baseline,atol=1e-12,rtol=1e-12)


@pytest.mark.parametrize("alpha,cap", [(np.float32(.4),np.float32(8.)),(Fraction(2,5),Fraction(8))])
def test_seasonal_supported_real_equal_float_configuration(series,alpha,cap):
    a=seasonal_median_ewma_stream_scores(series.tolist(),season=24,alpha=alpha,cap=cap)
    b=seasonal_median_ewma_stream_scores(series.tolist(),season=24,alpha=float(alpha),cap=float(cap))
    np.testing.assert_array_equal(a,b)


def test_gate_normalizes_low_boundary_before_multiplication():
    threshold=np.float32(.3)
    ratio=np.float32(.4)
    a=HysteresisAlertGate(threshold,lo_ratio=ratio,release_k=1,cooldown=0)
    b=HysteresisAlertGate(float(threshold),lo_ratio=float(ratio),release_k=1,cooldown=0)
    assert a.lo_threshold == b.lo_threshold
    vector=np.array([float(threshold),b.lo_threshold-1e-10,0.,float(threshold)])
    np.testing.assert_array_equal(a.apply(vector),b.apply(vector))


def test_huber_accepted_fraction_parameters_match_float():
    rng=np.random.default_rng(170)
    x=rng.normal(size=(80,3))
    m=NormalSubspace.fit(x)
    kwargs={"drift_alpha":Fraction(1,500),"huber_clip":Fraction(3,2),"smooth_alpha":Fraction(1,5),
            "fast_alpha":Fraction(11,20),"fast_weight":Fraction(17,20),"top2_weight":Fraction(7,20)}
    a=m.huber_drift_scores(x,**kwargs)
    b=m.huber_drift_scores(x,**{k:float(v) for k,v in kwargs.items()})
    np.testing.assert_array_equal(a,b)


def test_quad_finite_real_parameters_match_float():
    rng=np.random.default_rng(306)
    x=rng.normal(size=(90,3))
    weights=(Fraction(3,10),Fraction(3,10),Fraction(1,5),Fraction(1,5))
    a=MultivariateQuadDetector.fit(x,n_regimes=3,drift_alpha=Fraction(1,500),huber_clip=Fraction(6,5),ridge=Fraction(1,20),weights=weights)
    b=MultivariateQuadDetector.fit(x,n_regimes=3,drift_alpha=.002,huber_clip=1.2,ridge=.05,weights=tuple(float(v) for v in weights))
    np.testing.assert_array_equal(a.score(x),b.score(x))
