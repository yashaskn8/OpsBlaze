import numpy as np
from scripts.genesis34_temporal_precursor import (
    trajectory_features,
    build_reference,
    augment,
)


def _d(raw):
    a = np.asarray(raw, dtype=np.float32)
    n = len(a)
    x = np.tile(a[:, None], (1, 11))
    return {
        "raw": x,
        "normalized_precursor": np.tile(a[:, None], (1, 4)),
        "day": np.arange(n),
        "sn": np.zeros(n, int),
        "model": np.zeros(n, int),
    }


def test_recent_direction_no_reset_crossing():
    d = _d([0, 1, 1, 5, 3, 3, 4])
    x = trajectory_features(d, np.array([6, 4]))
    assert np.isclose(x[0, 0], np.log(5) - np.log(4))
    assert np.isclose(x[1, 0], np.log(4) - np.log(6))
    assert x[0, 16] == 2 and x[1, 16] == 1
    assert np.isnan(x[:, 8]).all()
    assert np.isclose(x[0, 4], 0.01)


def test_exact_gap_model_change_missing():
    d = _d([0, 1, 2, 3, 4, 5])
    d["day"][3:] += 1
    d["model"][5] = 1
    d["raw"][1, 0] = -1
    x = trajectory_features(d, np.array([2, 3, 4, 5]))
    assert np.isnan(x[[0, 1, 3], 0]).all()
    assert np.isclose(x[2, 0], np.log(5) - np.log(4))
    assert x[2, 16] == 1
    assert x[0, 16] == 0


def test_future_values_and_labels_irrelevant():
    d = _d([0, 0, 0, 1, 1, 2, 3, 4, 5])
    rows = np.array([3, 5])
    expected = trajectory_features(d, rows)
    d["raw"][6:] = 1e6
    d["normalized_precursor"][6:] = 1e6
    d["failure"] = np.ones(len(d["day"]))
    actual = trajectory_features(d, rows)
    assert np.array_equal(expected, actual, equal_nan=True)
    assert np.isfinite(actual[1, 8])


def test_tail_reference_uses_negative_measured_model_only():
    stats = np.zeros((220, 32), np.float32)
    stats[:, 16:] = 5
    stats[:110, :16] = 0
    stats[110:, :16] = 100.0
    models = np.r_[np.zeros(110, int), np.ones(110, int)]
    known = np.r_[np.ones(110, bool), np.zeros(110, bool)]
    reference = build_reference(stats, models, known)
    test = stats[[0, 0, 0]].copy()
    test[0, 0] = 10.0
    test[1, :16] = np.nan
    test[2, 0] = 10.0
    result = augment(test, np.array([0, 0, 1]), reference)
    assert result[0, 0] > 2 and result[0, 1] == 0
    assert np.isnan(result[1]).all()
    assert np.isnan(result[2]).all()
