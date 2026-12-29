"""Synthetic checks of the adaptive quantile combination and delayed clock."""

import math
from random import Random

import pytest

from scripts.genesis3_adaptive import HORIZONS, Forecaster, _Pool


def test_pinball_weights_learn_different_tails_and_forget_old_preferences():
    low = _Pool(0.05, 3)
    mid = _Pool(0.50, 3)
    high = _Pool(0.95, 3)
    experts = (10, 20, 30)
    for pool in (low, mid, high):
        assert pool.predict(experts) == 20
        for t in range(600):
            y = (10, 20, 20, 20, 30)[t % 5]
            pool.learn(experts, pool.predict(experts), y, 10)
    assert low.predict(experts) < 12
    assert 19 < mid.predict(experts) < 21
    assert high.predict(experts) > 28
    for _ in range(1200):
        low.learn(experts, low.predict(experts), 30, 10)
    assert low.predict(experts) > 28


def test_missing_targets_expire_and_warmup_is_horizon_specific():
    f = Forecaster()
    assert f.update(None) == {}
    for t in range(40):
        result = f.update(None if t == 9 else 5.0)
        assert tuple(result) == HORIZONS == (1, 3, 6)
        for h, methods in result.items():
            count = max(0, t + 1 - h) - (t >= 9)
            assert methods == {
                "adaptive": (5, 5, 5) if count >= 24 else (5, None, None)
            }
            assert len(f.states[h].scores) == count
    for _ in range(6):
        assert f.update(None)[1]["adaptive"] == (5, 5, 5)
    assert f.update(None) == {}


def test_horizon_six_never_backfills_a_missing_label():
    f = Forecaster()
    for y in (500, 15, 19, 9, 8, 7, None):
        issued = f.update(y)
    state = f.states[6]
    assert not state.scores
    assert not any(state.center.regret)
    point, _, _ = issued[6]["adaptive"]
    assert point >= 0
    f.update(15)
    assert list(state.scores) == [0]


@pytest.mark.parametrize("invalid", [True, "10", math.inf, math.nan, 10**500])
def test_reject_invalid_values_before_advancing_either_expert(invalid):
    a, b = Forecaster(), Forecaster()
    for v in range(32):
        a.update(v)
        b.update(v)
    with pytest.raises(ValueError):
        a.update(invalid)
    assert a.update(9) == b.update(9)
    with pytest.raises(ValueError):
        Forecaster(period=invalid)
    with pytest.raises(ValueError):
        Forecaster(lower=invalid)


def test_noisy_seasonal_stream_with_weekly_shift_and_occasional_outliers():
    rng = Random(811)
    f = Forecaster()
    errors = {h: [] for h in HORIZONS}
    misses = {h: [] for h in HORIZONS}
    naive = []
    values, issued = [], []
    for t in range(24 * 65):
        y = 100 + 25 * math.sin(math.tau * t / 24) + 15 * (t // 24 % 7 < 5)
        y += rng.gauss(0, 1.5) + 25 * (t % 157 == 0)
        if t >= 24 * 35:
            naive.append(abs(y - values[t - 24]))
            for h in HORIZONS:
                p, lo, hi = issued[t - h][h]["adaptive"]
                errors[h].append(abs(y - p))
                misses[h].append(not lo <= y <= hi)
        issued.append(f.update(y))
        values.append(y)
    for h in HORIZONS:
        assert sum(errors[h]) < sum(naive)
        assert 0.04 < sum(misses[h]) / len(misses[h]) < 0.17


@pytest.mark.parametrize("period", [2, 24, 168])
def test_ordered_finite_bounds_and_bounded_memory_across_gaps(period):
    f = Forecaster(period=period)
    for i in range(480):
        out = f.update((0, 1e100, None, 1e-100, 3)[i % 5])
        for h, methods in out.items():
            point, lo, hi = methods["adaptive"]
            assert math.isfinite(point) and point >= 0
            if i > 50:
                assert 0 <= lo <= point <= hi and math.isfinite(hi)
            assert len(f.states[h].pending) <= h
            assert len(f.states[h].scores) <= 336


def test_zero_to_active_transition_cannot_multiply_bounds_by_inverse_epsilon():
    model = Forecaster()
    for y in ([0] * 48 + [100] * 12 + [0] * 12) * 3:
        for methods in model.update(y).values():
            _, _, hi = methods["adaptive"]
            if hi is not None:
                assert hi < 1000
