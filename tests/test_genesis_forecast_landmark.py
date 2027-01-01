"""Endpoint, censor and probability identities; no field evaluation."""

import numpy as np
from scripts.genesis23_survival import periods, strict_cohort
from scripts.genesis26_competing_observation import observed_gap_truth

from scripts.genesis_forecast_landmark import (
    corrected_binary,
    holdout_serial,
    recorded_risk,
    sample_known,
    sample_unresolved,
)


def panel():
    # A failure after missing day1; B complete healthy horizon; C missing
    # and unresolved; D begins after administrative follow-up eligibility.
    return {
        "sn": np.array([0, 0, 0, 1, 1, 1, 1, 2, 2, 3], np.int32),
        "day": np.array([0, 2, 3, 0, 1, 2, 3, 0, 1, 3], np.int16),
        "model": np.zeros(10, np.int32),
        "failure": np.array([0, 1, 0, 0, 0, 0, 0, 0, 0, 0], np.int8),
        "raw": np.zeros((10, 11), np.float32),
        "cap": np.ones(10),
        "serials": ["a", "b", "c", "d"],
        "models": ["m"],
        "days": 4,
    }


def test_gap_positive_matches_actual_scorer():
    d = panel()
    p = strict_cohort(d)
    np.testing.assert_array_equal(p["rows"], [0, 3, 7])
    np.testing.assert_array_equal(p["target"], [1, 0, -1])
    assert observed_gap_truth(d, p["rows"][:1])[0]
    (r, _k, y), _ = periods(d, sampling=1)
    assert not ((r == 0) & (y == 1)).any()


def test_case_control_known_only():
    y = np.array([-1, 0, 1, -1, 1, 0])
    mask = sample_known(y, np.random.default_rng(1), neg=1)
    np.testing.assert_array_equal(mask, y >= 0)
    mask = sample_known(y, np.random.default_rng(1), neg=0.025)
    assert np.all(mask[y == 1])
    assert not mask[y < 0].any()


def test_unknown_model_never_relabels_failure():
    y = np.array([-1, 0, 1, -1, 1, 0])
    mask = sample_unresolved(y, np.random.default_rng(1), neg=0.025)
    assert mask[y < 0].all()
    assert not (y[y >= 0] < 0).any()


def test_case_control_probability_correction():
    true = np.array([0, 0.001, 0.03, 0.2, 1.0])
    neg = 0.025
    sampled = true / (true + (1 - true) * neg)
    np.testing.assert_allclose(corrected_binary(sampled, neg), true, atol=1e-14)


def test_event_probability_factorization():
    prob = recorded_risk(np.array([0.4, 0.5, 1.0, 0]), np.array([0.5, 0.2, 1.0, 0.2]))
    np.testing.assert_allclose(prob, [0.2, 0.4, 0, 0])


def test_partition_stable_across_dictionary_order():
    d = panel()
    a = dict(zip(d["serials"], holdout_serial(d), strict=True))
    d["serials"] = list(reversed(d["serials"]))
    b = dict(zip(d["serials"], holdout_serial(d), strict=True))
    assert a == b
