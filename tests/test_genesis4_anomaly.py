import numpy as np
import pytest

from scripts.genesis4_anomaly import predict


def test_constant_support_with_one_sparse_prolonged_departure():
    history = np.zeros((256, 16))
    stream = np.zeros((1100, 16))
    stream[40:1000, 11] = 1
    score, alert, threshold = predict(history, history, stream)
    assert np.isfinite(score).all() and np.isfinite(threshold)
    assert alert[40] and alert[999] and not alert[:40].any() and not alert[-1]
    assert score[999] > threshold


def test_broken_relationship_scores_above_familiar_joint_regimes():
    rng = np.random.default_rng(7813)
    latent = rng.normal(size=2500)
    regime = rng.choice([-5.0, 5.0], size=2500)
    rows = np.column_stack((regime + latent, regime + latent + rng.normal(0, .04, 2500),
                            regime + rng.normal(0, .2, 2500), rng.normal(size=2500)))
    test = rows[2100:].copy()
    test[100:180, 0] += 1.6
    score, alert, limit = predict(rows[:1400], rows[1400:2100], test)
    assert np.median(score[110:180]) > limit
    assert alert[110:180].mean() > .9
    short = predict(rows[:1400], rows[1400:2100], test[:201])
    np.testing.assert_allclose(short[0], score[:201], atol=1e-12)
    np.testing.assert_array_equal(short[1], alert[:201])
    assert short[2] == limit


def test_finite_wide_ranges_and_reject_bad_channel_width_and_infinity():
    fit = np.ones((12, 3))
    query = np.array([[1e100, -1e100, 1]])
    score, alert, _ = predict(fit, fit, query)
    assert np.isfinite(score).all() and alert.all()
    with pytest.raises(ValueError):
        predict(fit, fit[:, :2], query)
    with pytest.raises(ValueError):
        predict(fit, fit, np.array([[np.inf, 3, 2]]))


def test_chunk_boundary_and_channel_order_preserve_alerts():
    rng = np.random.default_rng(105)
    fit, cal, stream = (rng.standard_t(5, (n, 8)) for n in (4200, 2048, 2300))
    stream[1019:1043, 1] += 30
    original = stream.copy()
    scores, alerts, cut = predict(fit, cal, stream)
    prefix = predict(fit[:, ::-1], cal[:, ::-1], stream[:1031, ::-1])
    np.testing.assert_allclose(prefix[0], scores[:1031], atol=1e-10)
    np.testing.assert_array_equal(prefix[1], alerts[:1031])
    np.testing.assert_array_equal(stream, original)
    assert np.isclose(prefix[2], cut)


def test_hysteresis_rejects_single_moderate_peak_and_releases_on_tie():
    from scripts.genesis4_anomaly import _events

    scores = [0, 3, 0, 3, 3, 1.5, 1, 6, 0]
    flags = _events(scores, entry=2, immediate=5, release=1)
    assert flags.tolist() == [False, False, False, False, True, True, False, True, False]
