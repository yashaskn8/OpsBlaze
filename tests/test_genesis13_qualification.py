"""Boundary cases for the independent analyses. No private incidents or network access."""

import numpy as np
import pytest

from scripts.genesis13_acquisition import plan
from scripts.genesis13_audit import verify_ledger
from scripts.genesis13_future import contexts
from scripts.genesis13_identity import censor, fold
from scripts.genesis13_longitudinal import project
from scripts.genesis13_shift import posterior, risk
from scripts.genesis13_transfer import features
from scripts.genesis13_w3 import START
from scripts.genesis13_w3 import project as project_slots


def test_missing_candidate_set_is_a_miss_for_every_method():
    assert project({}) == ({}, {}, {"peak": [], "sustained": [], "peer": []})
    assert (
        features(np.zeros((5, 2)), np.ones((3, 2)), [("a", "cpu"), ("b", "cpu")]) == {}
    )


def test_relative_features_use_identity_for_grouping_only():
    rng = np.random.default_rng(3)
    a, b = rng.normal(size=(20, 2)), rng.normal(size=(15, 2))
    b[:, 0] += 3
    first = features(a, b, [("a", "cpu"), ("b", "cpu")])
    second = features(a, b, [("z", "cpu"), ("c", "cpu")])
    np.testing.assert_allclose(first["a"], second["z"])
    np.testing.assert_allclose(first["b"], second["c"])
    assert first["a"][2] > first["b"][2]


def test_fold_excludes_both_incidents_and_rows():
    names = [str(i) for i in range(30)]
    features = {name: [i] for i, name in enumerate(names)}
    for k in range(4):
        remaining = censor([(features, features, s) for s in names], k)
        assert remaining
        assert all(
            fold(label) != k and all(fold(s) != k for s in a | b)
            for a, b, label in remaining
        )


def test_joint_planner_retains_multi_service_resolution_and_budget():
    weights = {"a": {"x": 1, "y": 3}, "b": {"x": 1, "y": 3}}
    assert plan(weights, {"x": 1, "y": 2}, 1, 2) == (0.5625, "y")
    assert plan(weights, {"x": 1, "y": 2}, 2, 1) == (0.0625, "x")
    assert plan(weights, {"x": 1, "y": 2}, 2, 3)[0] == 1
    assert plan(weights, {"x": 2, "y": 2}, 2, 1) == (0, None)
    with pytest.raises(ValueError):
        plan({s: {} for s in range(6)}, {"x": 1}, 1, 1)


def test_timestamp_uses_earliest_failure_and_retains_missing_bins():
    row = {"msm_id": 1001, "prb_id": 5, "sent": 3, "rcvd": 2}
    panel = project_slots(
        [
            {**row, "timestamp": START + 83},
            {**row, "timestamp": START + 68},
            {**row, "timestamp": START + 300, "rcvd": 4},
        ],
        [5],
    )
    assert panel[0, 0, 6] == 68
    assert np.isnan(panel[0, 1]).all()


def test_immediate_zero_lead_and_missing_follow_up_cannot_earn_credit():
    loss = np.zeros((1, 580))
    loss[0, [576, 579]] = [1, np.nan]
    p = np.full_like(loss, 0.5)
    hits, sent, censored, _ = verify_ledger(loss, np.zeros_like(loss), p, 0.1, 2, 288)
    assert not hits and sent == 2 and censored == 1


def test_exposure_features_cannot_peek_at_the_next_outage():
    panel = np.zeros((2, 80, 6))
    panel[:, 30:32] = np.nan
    prefix = contexts(panel[:, :40])
    panel[0, 40:, 0] = 1
    np.testing.assert_equal(contexts(panel)[:, :40], prefix)


def test_recalibration_requires_verified_binary_labels():
    x = np.linspace(-2, 2, 40)
    with pytest.raises(ValueError):
        posterior(x, np.full_like(x, 2), np.zeros(2), np.eye(2))
    fit = posterior(x, (x > 0).astype(int), np.zeros(2), np.eye(2))
    p = risk(x, fit)
    assert (np.diff(p) > 0).all() and 0 < p.min() < p.max() < 1
