"""Direct numerical and lifecycle contracts, not anomaly benchmark outcomes."""
import numpy as np
import pytest

from backend.evaluation.normal_subspace import MultivariateQuadDetector, NormalSubspace
from backend.timeseries_intelligence import (
    CausalMultiScaleEWMAState,
    HysteresisAlertGate,
    multiscale_ewma_stream_scores,
    seasonal_median_ewma_stream_scores,
)


def test_zero_calibration_gate_does_not_create_or_latch_empty_alert():
    gate = HysteresisAlertGate(0.0, release_k=2, cooldown=0)
    observed = gate.apply(np.array([0., 0., 0., 2., 0., 0., 2.]))
    np.testing.assert_array_equal(observed, [False, False, False, True, True, False, True])


def test_zero_release_boundary_recovers_and_preserves_positive_entry_equality():
    gate = HysteresisAlertGate(2.0, lo_ratio=0.0, release_k=2, cooldown=0)
    observed = gate.apply(np.array([0., 2., 0., 0., 2.]))
    np.testing.assert_array_equal(observed, [False, True, True, False, True])


def test_existing_positive_threshold_release_equality_and_cooldown_contract():
    gate = HysteresisAlertGate(2., lo_ratio=.5, release_k=2, cooldown=2)
    observed = gate.apply(np.array([2., 1., .5, .5, 3., 3., 3.]))
    np.testing.assert_array_equal(observed, [True, True, True, False, False, False, True])


@pytest.mark.parametrize("settings", [
    {"alpha": float("nan")}, {"alpha": 0.}, {"alpha": 2.},
    {"long_weight": -1.}, {"long_weight": float("inf")},
    {"cap": float("inf")}, {"cap": -1.},
])
def test_batch_multiscale_rejects_invalid_parameters(settings):
    with pytest.raises(ValueError, match="multiscale"):
        multiscale_ewma_stream_scores([1.] * 500, **settings)


def test_incremental_multiscale_rejects_infinite_cap_and_oversized_integer_without_mutation():
    with pytest.raises(ValueError, match="multiscale"):
        CausalMultiScaleEWMAState(cap=float("inf"))
    model = CausalMultiScaleEWMAState()
    model.update(1.)
    before = model.seen
    with pytest.raises(ValueError, match="numeric"):
        model.update(10**1000)
    assert model.seen == before
    assert model.update(1.) == 0.


def test_seasonal_smoother_rejects_unbounded_cap():
    with pytest.raises(ValueError, match="smoothing"):
        seasonal_median_ewma_stream_scores([1.] * 500, cap=float("inf"))


@pytest.fixture
def history():
    rng = np.random.default_rng(199)
    return rng.normal(size=(48, 3))


@pytest.mark.parametrize("settings", [
    {"drift_alpha": float("nan")}, {"huber_clip": float("nan")},
    {"smooth_alpha": -0.5}, {"fast_alpha": float("nan")},
    {"fast_weight": float("inf")}, {"top2_weight": float("nan")},
])
def test_huber_scoring_rejects_invalid_hyperparameters(history, settings):
    model = NormalSubspace.fit(history)
    with pytest.raises(ValueError, match="hyperparameters"):
        model.huber_drift_scores(history, **settings)


@pytest.mark.parametrize("settings,match", [
    ({"huber_clip": float("nan")}, "hyperparameters"),
    ({"ridge": float("inf")}, "hyperparameters"),
    ({"n_regimes": 33}, "hyperparameters"),
    ({"weights": (float("nan"), 0.2, 0.2, 0.2)}, "weights"),
    ({"weights": (1e308, 1e308, 1e308, 1e308)}, "weights"),
])
def test_quad_fit_rejects_invalid_or_unbounded_hyperparameters(history, settings, match):
    with pytest.raises(ValueError, match=match):
        MultivariateQuadDetector.fit(history, **settings)

@pytest.mark.parametrize("values", [np.array([True, False]), np.array(["1.0", "0.0"])])
def test_gate_batch_rejects_non_numeric_witnesses_without_changing_state(values):
    gate = HysteresisAlertGate(1., release_k=1, cooldown=0)
    with pytest.raises(ValueError, match="numeric"):
        gate.apply(values)
    assert not gate.active
    assert gate.update(1.)  # ordinary positive inclusive entry preserved


def test_multiscale_numpy_numeric_scalars_match_batch():
    values = np.linspace(0., 1., 400)
    state = CausalMultiScaleEWMAState()
    actual = np.array([state.update(v) for v in values])
    expected = multiscale_ewma_stream_scores(values.tolist())
    np.testing.assert_allclose(actual,expected,atol=1e-12,rtol=1e-12)
