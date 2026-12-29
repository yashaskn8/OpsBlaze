import numpy as np
import pytest

from scripts.genesis4_causal import _prediction_design, localize
from scripts.genesis4_causal_controls import localize_control


def observations(seed=314):
    rng = np.random.default_rng(seed)

    def draw(shape):
        innovations = rng.normal(size=(*shape, 4))
        innovations[..., 1] += 1.4 * innovations[..., 0]
        return innovations

    return draw((640,)), draw((39, 32)), draw((32,))


def test_independent_interventions_and_propagated_child():
    fit, calibration, observed = observations()
    observed[:, 0] += 4
    observed[:, 1] += 5.6
    observed[16:, 3] -= 5
    result = localize(fit, calibration, observed, (((0, 1),),))
    assert result.selected == (0, 3)
    assert set(result.ranking[:2]) == {0, 3}
    assert result.propagation_nodes == (1,)
    assert result.propagation_edges == ((0, 1),)
    assert (0, 3) in result.alternatives
    assert result.complete


def test_orientation_disagreement_and_duplicate_graphs():
    fit, calibration, observed = observations()
    for values in (fit, calibration, observed):
        values[..., 1] = values[..., 0] + 0.03 * values[..., 2]
    observed[:, :2] += 5
    graph = ((0, 1),)
    reverse = ((1, 0),)
    a = localize(fit, calibration, observed, (graph, reverse))
    b = localize(fit, calibration, observed, (reverse, graph, reverse))
    assert a == b
    assert a.selected == () and set(a.ambiguous) == {0, 1}
    assert {(0,), (1,)} <= set(a.alternatives)
    assert not a.complete


def test_reference_estimates_serial_regime_and_saturating_response():
    fit, calibration, observed = observations()
    for values in (fit, calibration, observed):
        for t in range(1, values.shape[-2]):
            values[..., t, 2] += 0.77 * values[..., t - 1, 2]
        values[..., 1] = 3 * np.tanh(values[..., 0]) + 0.12 * values[..., 3]
    observed[:, 0] += 4
    observed[:, 1] = 3 * np.tanh(observed[:, 0]) + 0.12 * observed[:, 3]
    result = localize(fit, calibration, observed, (((0, 1),),))
    assert 2 in result.serial_nodes and 1 in result.nonlinear_nodes
    assert result.selected == (0,)
    assert 1 in result.ambiguous and not result.complete
    assert {(0,), (0, 1)} <= set(result.alternatives)


def test_repeated_predictions_share_coefficient_error():
    reference = np.linspace(-2., 2., 100)[:, None]
    query = np.full((1, 12, 1), 3.)
    design = _prediction_design(query, reference, 0.)[0]
    x = np.column_stack((np.ones(len(reference)), reference))
    row = np.array([1., 3.])
    expected = row @ np.linalg.solve(x.T @ x, row)
    assert np.allclose(design @ design.T, np.full((12, 12), expected))
    assert np.sum(design.sum(axis=0)**2) == pytest.approx(144 * expected)


def test_correlated_residuals_leave_common_driver_alternative():
    fit, calibration, observed = observations()
    for values in (fit, calibration, observed):
        values[..., 1] = values[..., 0] + 0.05 * values[..., 1]
    observed[:, :2] += 4
    result = localize(fit, calibration, observed, ((),))
    assert result.shared_driver_possible and not result.complete
    assert () in result.alternatives and (0, 1) in result.alternatives


def test_null_rank_validation_and_control_abstention():
    fit, calibration, _ = observations()
    common = np.repeat(calibration[:1], len(calibration), axis=0)
    result = localize(fit, common, common[0], ((),))
    assert result.selected == () and sorted(result.ranking) == list(range(4))
    with pytest.raises(ValueError):
        localize(fit, common, common[0], (((0, 1), (1, 0)),))
    damaged = common[0].copy()
    damaged[0, 0] = np.nan
    with pytest.raises(ValueError):
        localize(fit, common, damaged, ((),))
    for version in ("default", "v4"):
        baseline = localize_control(fit, calibration, common[0], ((),), version=version)
        assert sorted(baseline.ranking) == list(range(4))
        assert len(baseline.selected) <= 1 and not baseline.complete
