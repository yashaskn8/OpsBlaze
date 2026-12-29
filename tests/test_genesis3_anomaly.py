import numpy as np
import pytest

from scripts.genesis3_anomaly import predict


def test_tail_extension_resolves_beyond_fit_and_ties_release():
    fit = np.tile(np.arange(-5, 6)[:, None], (1, 3))
    cal = np.zeros((100, 3))
    strengths = []
    for magnitude in (0, 100, 1000, 1e100):
        score, alert, threshold = predict(fit, cal, np.array([[magnitude, 0, 0]]))
        assert score.shape == alert.shape == (1,)
        assert np.isfinite(score).all()
        assert alert.dtype == bool
        assert bool(alert[0]) == (magnitude > 0)
        strengths.append(score[0])
    assert strengths[0] == threshold
    assert np.all(np.diff(strengths) > 0)


def test_prefix_calibration_and_order_invariance():
    rng = np.random.default_rng(413)
    fit, cal, test = (rng.normal(size=(n, 7)) for n in (400, 200, 2400))
    original = test.copy()
    scores, alerts, threshold = predict(fit, cal, test)
    prefix, flags, high = predict(fit, cal, test[:2051])
    np.testing.assert_array_equal(scores[:2051], prefix)
    np.testing.assert_array_equal(alerts[:2051], flags)
    np.testing.assert_array_equal(alerts, scores > threshold)
    assert high == threshold
    history, _, _ = predict(fit, cal, cal)
    assert threshold == np.quantile(history, 0.99, method="higher")
    permuted = predict(fit[:, ::-1], cal[:, ::-1], test[:, ::-1])
    np.testing.assert_allclose(scores, permuted[0], atol=1e-12)
    np.testing.assert_array_equal(alerts, permuted[1])
    np.testing.assert_array_equal(test, original)


def test_stable_channel_abstention_and_temporal_response():
    fit = np.zeros((60, 4))
    fit[::2, 0] = 1
    fit[1::2, 0] = -1
    steady = np.zeros((2000, 4))
    steady[:, 0] = 2
    cal = np.zeros_like(fit)
    score, flags, threshold = predict(fit, cal, steady)
    assert threshold == 0
    assert flags.all()
    assert score[10] > score[0] > score[-1]
    steady[:, 1] = 1e100
    np.testing.assert_array_equal(score, predict(fit, cal, steady)[0])
    with pytest.raises(ValueError, match="constant"):
        predict(cal, cal, steady)


def test_prior_location_and_strict_entry_match_scalar_reference():
    fit = np.tile([[-1, -1], [1, 1]], (5, 1))
    test = np.array([[100, -1], [100, 1], [0, -4], [0, 0]], dtype=float)
    center = np.zeros(2)
    smooth = 0
    expected = []
    for row in test:
        z = np.sign(row) * np.sqrt(np.abs(row) * 1.349 / 2)
        current = np.mean(np.abs(z - center))
        smooth += 0.2 * (current - smooth)
        expected.append(max(0.75 * current, smooth))
        center += (z - center) / 256
    scores, flags, high = predict(fit, test, test)
    np.testing.assert_allclose(scores, expected, rtol=1e-12)
    assert high == max(scores)
    assert not flags.any()


@pytest.mark.parametrize(
    "invalid",
    [
        np.zeros((20, 2)),
        np.zeros((0, 3)),
        np.zeros((50001, 3)),
        np.zeros((20, 3), dtype=bool),
        np.zeros(10),
        np.full((3, 3), np.nan),
        np.full((5, 3), np.inf),
        np.full((5, 3), 1e101),
    ],
)
def test_reject_invalid_streams(invalid):
    x = np.arange(90).reshape(30, 3)
    for streams in ((x, x, invalid), (x, invalid, x), (invalid, x, x)):
        with pytest.raises(ValueError):
            predict(*streams)


def test_dev_only_separates_predictions_and_scores_strict_starts(monkeypatch):
    from scripts import genesis3_anomaly_dev as replay

    accesses = []

    def synthetic_load(root, machine, role, split):
        assert split == "dev"
        assert machine in {"machine-1-3", "machine-2-3", "machine-3-3"}
        accesses.append(role)
        if role == "test_label":
            return np.array([False, True, True, True, False, True])
        return np.arange(36).reshape(18, 2) if role == "train" else np.zeros((6, 2))

    def synthetic_predict(fit, cal, test):
        assert "test_label" not in accesses
        assert len(fit) == 12 and len(cal) == 6
        values = np.array([0, 1, 0, 1, 1, 1], dtype=float)
        return values, values > 0, 0

    monkeypatch.setattr(replay, "load", synthetic_load)
    monkeypatch.setattr(replay, "predict", synthetic_predict)
    monkeypatch.setattr(replay, "ARMS", ("signed_root",))
    report = replay.run()
    assert not any(
        key.endswith("_delays_samples")
        for arms in report["machines"].values()
        for key in arms["signed_root"]
    )
    stats = report["summary"]["signed_root"]
    assert stats["episodes"] == stats["starts"] == 6
    assert stats["hits"] == stats["duplicate_starts_within_episode"] == 3
    assert stats["strict_event_f1"] == stats["pooled_fpr"] == 0.5
