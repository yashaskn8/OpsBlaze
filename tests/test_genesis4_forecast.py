import numpy as np
import pytest

from scripts.genesis4_forecast import forecast


def test_constant_windows_and_finite_ordered_outputs_at_extreme_scale():
    for level in (0., 13., np.finfo(float).max):
        assert forecast([level] * 500) == {h: (level,) * 3 for h in (1, 3, 6)}
    x = np.resize([0., np.finfo(float).max, 1e-308, 2.], 500)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        for point, low, high in forecast(x).values():
            assert np.isfinite(high) and 0 <= low <= point <= high


def test_weekly_recurrence_with_irregular_hourly_shape():
    rng = np.random.default_rng(872)
    x = np.resize(60 + rng.uniform(0, 120, 168), 520)
    original = x.copy()
    estimates = forecast(x[:500])
    for h, (point, low, high) in estimates.items():
        assert low <= point <= high and abs(point - x[499 + h]) < 1
    np.testing.assert_array_equal(x, original)
    assert forecast(x[:500].tolist()) == estimates


def test_historical_weights_only_use_labels_matured_at_each_origin():
    from scripts.genesis4_forecast import _combine

    rng = np.random.default_rng(821)
    origins = np.r_[np.arange(350, 494), 499]
    experts = rng.uniform(4, 20, (145, 4))
    targets = rng.uniform(4, 20, 144)
    points = _combine(origins, experts, targets, np.ones(145), 6)
    changed = targets.copy()
    changed[75:] = 800
    altered = _combine(origins, experts, changed, np.ones(145), 6)
    np.testing.assert_array_equal(points[:81], altered[:81])
    assert np.any(points[81:] != altered[81:])


@pytest.mark.parametrize("bad", [[], [0] * 501, [True] * 500, ["1"] * 500,
                                 [0] * 499 + [np.nan], [-1.] * 500,
                                 np.full((500, 1), 3.), [10**500] * 500])
def test_rejects_invalid_window(bad):
    with pytest.raises(ValueError):
        forecast(bad)
