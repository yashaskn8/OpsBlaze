"""Synthetic streams only. Check the prequential clock and calibration."""

import math
from random import Random

import numpy as np
import pytest

from scripts.genesis3_direct import HORIZONS, Forecaster


def test_explicit_missing_slots_expire_targets_without_training():
    model = Forecaster()
    assert model.update(None) == {}
    assert model.update(23)[6]["direct"] == (23, None, None)
    for _ in range(6):
        assert model.update(None)[6]["direct"] == (23, None, None)
    for _ in range(6):
        assert model.update(None) == {}
    assert model.update(11)[6]["direct"] == (11, None, None)
    state = model.states[6]
    assert not state.errors.ordered
    assert not np.any(state.gram)


def test_missing_target_expires_but_next_target_uses_its_own_issue_time_scale():
    model = Forecaster()
    for y in (20, 40, 19, 20, 39, 5, None):
        model.update(y)
    state = model.states[6]
    assert not state.errors.ordered
    assert not np.any(state.gram)
    model.update(39)
    # Only slot 1's forecast matures. Scale = 5% of 40, spread = scale / 4.
    assert state.errors.ordered == [2.0]
    assert state.gram[0, 0] == 1.0
    assert state.rhs[0] == -0.5


def test_calibrate_only_from_observed_maturities_of_each_horizon():
    model = Forecaster()
    for t in range(40):
        result = model.update(None if t == 12 else 5)
        assert tuple(result) == HORIZONS == (1, 3, 6)
        for h, methods in result.items():
            count = max(0, t + 1 - h) - (t >= 12)
            assert methods == {"direct": (5, 5, 5) if count >= 24 else (5, None, None)}
            assert len(model.states[h].errors.ordered) == count


@pytest.mark.parametrize("invalid", [True, "1", math.inf, math.nan, 10**500])
def test_invalid_observations_do_not_consume_pending_forecasts(invalid):
    a, b = Forecaster(), Forecaster()
    a.update(1)
    b.update(1)
    with pytest.raises(ValueError):
        a.update(invalid)
    assert a.update(3) == b.update(3)
    with pytest.raises(ValueError):
        Forecaster(lower=invalid)
    with pytest.raises(ValueError):
        Forecaster(period=invalid)


def test_learns_daily_ramps_and_weekly_levels_with_delayed_feedback():
    rng = Random(2026)
    model = Forecaster()
    issued = {}
    misses = {h: [] for h in HORIZONS}
    errors = {h: [] for h in HORIZONS}
    daily = []
    values = []
    for t in range(24 * 70):
        y = 100 + 20 * math.sin(math.tau * t / 24) + 10 * (t // 24 % 7 < 5)
        y += rng.gauss(0, 1)
        if t >= 24 * 35:
            daily.append(abs(y - values[t - 24]))
            for h in HORIZONS:
                point, lo, hi = issued[t - h][h]["direct"]
                errors[h].append(abs(y - point))
                misses[h].append(not lo <= y <= hi)
        values.append(y)
        issued[t] = model.update(y)
    for h in HORIZONS:
        assert sum(errors[h]) < sum(daily)
        assert 0.05 < sum(misses[h]) / len(misses[h]) < 0.16


@pytest.mark.parametrize("period", [2, 24, 168])
def test_finite_bounded_state_despite_gaps_and_jumps(period):
    model = Forecaster(period=period, lower=0.0)
    for t in range(400):
        for h, methods in model.update((1e100, 0, None, 1e-100)[t % 4]).items():
            point, lo, hi = methods["direct"]
            assert math.isfinite(point) and point >= 0
            if lo is not None:
                assert 0 <= lo <= point <= hi and math.isfinite(hi)
            assert len(model.states[h].pending) <= h
            assert len(model.states[h].errors.ordered) <= 96
