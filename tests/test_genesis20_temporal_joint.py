import numpy as np
from scripts.genesis20_temporal_joint import joint_hypotheses, observational_twins


def test_recorded_filter_and_two_real_delays_can_be_identical():
    a, b, g1, g2 = observational_twins()
    np.testing.assert_allclose(a, b, atol=1e-12)
    assert g1 != g2
    one = joint_hypotheses(a)
    two = joint_hypotheses(b)
    assert one.edge_lags == two.edge_lags
    assert one.status == two.status == "competing_observational_models_only"


def test_joint_family_is_not_a_certificate_under_repeated_lags():
    rng = np.random.default_rng(82457)
    x = rng.normal(size=(850, 5))
    x[2:, 1] += 0.87 * x[:-2, 0]
    x[3:, 1] -= 0.46 * x[:-3, 0]
    x[4:, 2] += 1.05 * x[:-4, 1]
    before = x.copy()
    r = joint_hypotheses(x)
    assert r.edge_lags == {(0, 1, 2), (0, 1, 3), (1, 2, 4)}
    assert r.status == "competing_observational_models_only"
    np.testing.assert_array_equal(x, before)


def test_scope_degenerate_observations_never_force_confirmation():
    x = np.ones((160, 4))
    r = joint_hypotheses(x)
    assert not r.edge_lags
    assert r.status == "degenerate_observation"
