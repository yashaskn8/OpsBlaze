"""Strict-positive accepted Real parameters must remain positive after conversion."""
from fractions import Fraction

import numpy as np
import pytest

from backend.evaluation.normal_subspace import NormalSubspace,MultivariateQuadDetector
from backend.timeseries_intelligence import CausalMultiScaleEWMAState,multiscale_ewma_stream_scores,seasonal_median_ewma_stream_scores

TINY = Fraction(1,10**1000)


@pytest.mark.parametrize("param",["alpha","cap"])
def test_multiscale_underflow_rejected_before_scoring(param):
    settings={param:TINY}
    with pytest.raises(ValueError,match="multiscale"):
        CausalMultiScaleEWMAState(**settings)
    with pytest.raises(ValueError,match="multiscale"):
        multiscale_ewma_stream_scores([1.]*400+[101.],**settings)


@pytest.mark.parametrize("param",["alpha","cap"])
def test_seasonal_positive_parameters_never_underflow_to_zero(param):
    with pytest.raises(ValueError,match="smoothing"):
        seasonal_median_ewma_stream_scores([1.]*600+[101.],**{param:TINY})


@pytest.mark.parametrize("param",["huber_clip","smooth_alpha","fast_alpha"])
def test_huber_strict_positive_parameters_reject_representable_zero(param):
    rng=np.random.default_rng(37);x=rng.normal(size=(150,3))
    model=NormalSubspace.fit(x)
    with pytest.raises(ValueError,match="hyperparameters"):
        model.huber_drift_scores(x,**{param:TINY})


@pytest.mark.parametrize("param",["ridge","huber_clip"])
def test_quad_strict_positive_parameters_reject_representable_zero(param):
    rng=np.random.default_rng(39);x=rng.normal(size=(100,3))
    with pytest.raises(ValueError,match="hyperparameters"):
        MultivariateQuadDetector.fit(x,n_regimes=2,**{param:TINY})
