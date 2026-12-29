"""Observable-only clock, retrieval and feedback controls for the offline candidate."""

import math

import pytest

from scripts.genesis3_forecast import HORIZONS, METHODS, Forecaster


def test_missing_slots_expire_points_without_training_and_ages_are_absolute():
    f = Forecaster()
    assert f.update(None) == {}
    assert f.update(0)[6]["analogue"] == (0.0, None, None)
    for _ in range(6):
        assert f.update(None)[1]["analogue"] == (0.0, None, None)
    assert f.update(None) == {}
    assert all(not state.errors.ordered for state in f.states.values())
    assert f.update(10)[1]["analogue"] == (10.0, None, None)


def test_intervals_only_after_24_observed_maturities_for_that_horizon():
    f = Forecaster()
    for slot in range(31):
        for h, methods in f.update(3).items():
            assert tuple(methods) == METHODS
            expected = (3, 3, 3) if slot >= 23 + h else (3, None, None)
            assert methods["analogue"] == expected
            assert len(f.states[h].errors.ordered) == max(0, slot + 1 - h)


def test_target_missing_at_horizon_six_is_never_backfilled():
    f = Forecaster()
    issued = f.update(15)
    state = f.states[6]
    for value in (12, 30, 90, 4, 7, None):
        f.update(value)
        assert not state.errors.ordered
    f.update(0)
    assert state.errors.ordered == [12]
    assert issued[6]["analogue"] == (15, None, None)


def test_missing_yesterdays_targets_retrieves_older_observed_continuations():
    f = Forecaster()
    for i in range(24 * 20):
        value = None if i // 24 == 19 and i % 24 in (0, 2, 5) else i % 24
        out = f.update(value)
    for h in HORIZONS:
        assert out[h]["analogue"][0] == pytest.approx(h - 1, abs=0.1)


def test_independent_first_match_and_delayed_weight_update():
    # At origin 36, the first complete 12-slot historical context is 0..11.
    # The offset between the two contexts is 24. With identical earlier losses,
    # h=1 combines 35, 12, 36 and 12 equally. The target is still unobserved.
    f = Forecaster()
    for i in range(36):
        out = f.update(i)
    assert out[1]["analogue"][0] == pytest.approx(23.75)
    assert out[6]["analogue"][0] == pytest.approx((35 + 17 + 41 + 17) / 4)
    out = f.update(36)
    old = 1 - 0.98**35
    losses = [0.98 * old + 0.02 * error for error in (1, 24, 0, 24)]
    weights = [(0.05 + x / max(losses)) ** -4 for x in losses]
    expected = sum(a * b for a, b in zip(weights, (36, 13, 37, 13), strict=True))
    assert out[1]["analogue"][0] == pytest.approx(expected / sum(weights))
    assert out[6]["analogue"][0] == pytest.approx((36 + 18 + 42 + 18) / 4)


@pytest.mark.parametrize("overlap", [5, 6])
def test_masked_overlap_and_missing_continuation_are_distinct(overlap):
    f = Forecaster()
    for i in range(36):
        out = f.update(None if overlap <= i < 12 or i == 14 else i)
    # The 12-slot query requires six aligned readings. At h=3, slot 14 is
    # unavailable even when enough of the historical context was observed.
    assert out[1]["analogue"][0] == pytest.approx(23.75 if overlap == 6 else 35)
    assert out[3]["analogue"][0] == pytest.approx(35)


@pytest.mark.parametrize("invalid", [True, "4", math.inf, math.nan, 10**500])
def test_fail_before_mutating_clock_or_feedback(invalid):
    a, b = Forecaster(), Forecaster()
    a.update(1)
    b.update(1)
    with pytest.raises(ValueError):
        a.update(invalid)
    assert a.update(9) == b.update(9)
    assert a.states == b.states
    with pytest.raises(ValueError):
        Forecaster(lower=invalid)
    with pytest.raises(ValueError):
        Forecaster(period=invalid)


@pytest.mark.parametrize("period", [2, 24, 168])
def test_bounded_finite_forecasts_through_gaps_and_large_level_changes(period):
    f = Forecaster(period=period, lower=None)
    for i in range(1200):
        value = (1e100, -1e100, 0, 3, None, 1e-100)[i % 6]
        for h, methods in f.update(value).items():
            point, lo, hi = methods["analogue"]
            assert math.isfinite(point)
            if lo is not None:
                assert math.isfinite(lo) and lo <= point <= hi and math.isfinite(hi)
            assert len(f.states[h].pending) <= h
            assert len(f.states[h].errors.ordered) <= 96
    assert len(f.history) <= 28 * period + 12
