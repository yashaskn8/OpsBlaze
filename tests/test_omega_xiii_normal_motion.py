"""Normal-only estimation and strict completed-motion context contracts."""

from __future__ import annotations

import numpy as np
import pytest

from backend.evaluation.normal_motion_quantile import (
    exceedance_score,
    fit_normal_motion_quantile,
    motion_features,
)


def test_motion_features_and_context_are_prefix_only():
    x = np.cumsum(np.random.default_rng(65).integers(-5, 6, size=400)).astype(float)
    full = motion_features(x)
    for end in (1, 2, 18, 48, 101, 289, 399):
        np.testing.assert_array_equal(motion_features(x[:end]), full[:end])
    changed = x.copy()
    changed[200:] += 10_000
    mutated = motion_features(changed)
    np.testing.assert_array_equal(mutated[:200], full[:200])
    np.testing.assert_array_equal(mutated[200, 1:], full[200, 1:])
    assert mutated[200, 0] > full[200, 0]


def test_motion_unit_and_flatness_behavior():
    x = np.cumsum(np.random.default_rng(8).integers(-2, 3, size=500)).astype(float)
    np.testing.assert_allclose(
        motion_features(x), motion_features(8 * x + 32), atol=1e-10, rtol=1e-10
    )
    assert np.all(motion_features(np.full(200, 17.0))[:, 0] == 0)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        assert np.isfinite(motion_features([0.0, 1e-220, 1e100, -1e100, 0.0])).all()


def test_normal_only_fit_does_not_consume_positive_rows():
    x = motion_features(np.cumsum(np.random.default_rng(77).normal(size=220)))
    y = np.zeros(220, dtype=int)
    y[::5] = 1
    mutated = x.copy()
    mutated[y == 1] = 29
    model = fit_normal_motion_quantile([(x, y)])
    alternative = fit_normal_motion_quantile([(mutated, y)])
    np.testing.assert_array_equal(
        exceedance_score(model, x), exceedance_score(alternative, x)
    )
    assert np.isfinite(exceedance_score(model, x)).all()
    with pytest.raises(ValueError):
        fit_normal_motion_quantile([(x, np.ones(220, dtype=int))])
    with pytest.raises(ValueError):
        fit_normal_motion_quantile([(x, y[:-1])])
    with pytest.raises(ValueError):
        fit_normal_motion_quantile([(np.full(x.shape, np.iinfo(np.int64).min), y)])


@pytest.mark.parametrize("bad", [[], [True], [[1]], [np.nan], [1e101], ["2"]])
def test_motion_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        motion_features(bad)


def test_paired_assessment_preserves_point_and_event_units():
    from scripts.run_omega_xiii_motion_quantile_dev import assess as motion_assess
    from scripts.run_omega_xiii_recurrence_dev import assess as recurrence_assess

    assets = ["test"]
    rows = {
        "test": {
            "truth": np.array([0, 1, 1, 0, 1, 0]),
            "times": np.arange(6) * 10.0,
            "windows": [(1, 2), (4, 4)],
            "x": np.zeros((6, 28)),
        }
    }
    scores = {"test": np.array([0.2, 0.7, 0.7, 0.1, 0.9, 0.8])}
    current = motion_assess(rows, scores, assets, 0.5)
    prior = recurrence_assess(rows, scores, assets, 0.5)
    prior.pop("recurrence_diagnostic")
    assert current == prior
    assert current["tp"] == 3 and current["fp"] == 1
    assert current["event_hits"] == 2 and current["false_alert_starts"] == 0
