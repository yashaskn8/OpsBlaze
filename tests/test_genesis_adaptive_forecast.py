"""Numerical controls, not evidence of forecasting generalization."""
import math

from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster, Horizon, Interval


def test_future_cannot_change_issued_predictions():
    # Future and missing labels after a specified origin cannot alter earlier
    # forecasts; missing hours count as elapsed time, not admitted training.
    a = [float(i % 24 + 2) if i % 11 else None for i in range(215)]
    b = a[:199] + [10000.0] * 16
    first, second = AdaptiveForecaster(freeze_at=100), AdaptiveForecaster(freeze_at=100)
    for value, changed in zip(a[:199],b[:199],strict=True):
        assert first.update(value) == second.update(changed)
    previous = first.update(a[199])
    altered = second.update(b[199])
    assert previous != altered


def test_six_step_target_not_available_at_five_steps_and_missing_not_learned():
    horizon = Horizon(6,24,freeze_at=100)
    h = 6
    horizon.forecast(10,[1.,2.,3.,4.,5.],1.,0.)
    for i in range(10,10+h-1):
        horizon.mature(i,99.)
        assert len(horizon.intervals["online"].scores) == 0
        assert horizon.totals == [0.]*5
    horizon.mature(15,None)
    assert len(horizon.recent) == 0
    assert horizon.totals == [0.]*5
    horizon.forecast(16,[1.,2.,3.,4.,5.],1.,0.)
    horizon.mature(21,9.)
    assert horizon.totals == [8.,7.,6.,5.,4.]
    assert len(horizon.recent) == 1


def test_adaptive_state_intervals_are_ordered_and_bounded():
    model = AdaptiveForecaster(freeze_at=168)
    for i in range(1200):
        output = model.update(None if i%41 == 0 else (i%24)*1.5+10)
        for methods in output.values():
            for p, lo, hi in methods.values():
                assert math.isfinite(p) and p >= 0
                if lo is not None:
                    assert 0 <= lo <= p <= hi and math.isfinite(hi)
    for h, state in model.states.items():
        assert len(state.pending) <= h
        assert all(len(c.scores)<=96 for c in state.intervals.values())
        assert len(state.recent)<=168
    assert len(model.values)<=24*7+8


def test_aci_miss_decreases_alpha_and_missing_does_not_trigger_feedback():
    interval = Interval("adaptive")
    for _ in range(24):
        interval.observe(11.0,10.0,1.0,())
    _,_,options = interval.issue(10.,1.,0.)
    initial = tuple(interval.alpha)
    interval.observe(100.,10.,1.,options)
    assert all(after<old for after,old in zip(interval.alpha, initial, strict=True))


def test_frozen_model_never_learns_after_cutoff():
    model = AdaptiveForecaster(freeze_at=168)
    for i in range(170):
        model.update(float(i%24))
    chosen = {h:(s.frozen,tuple(s.totals)) for h,s in model.states.items()}
    for i in range(500):
        model.update(float(i%7)**2)
    assert chosen == {h:(s.frozen,tuple(s.totals)) for h,s in model.states.items()}
