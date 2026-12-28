"""Causal receipt controls, not claims of accuracy improvement."""
import random

import pytest

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw


def test_zero_delay_exact_selected_arm_parity():
    rng=random.Random(179)
    immediate=StandaloneOnlineRaw(freeze_at=300)
    delayed=DelayedOnlineRaw(max_delay=6)
    for i in range(1400):
        value=None if i%11==0 or 400<=i<650 else rng.randrange(200)
        assert immediate.update(value)==delayed.step([] if value is None else [(i,value)])


def test_late_receipt_never_matures_before_arrival_or_twice():
    model=DelayedOnlineRaw(max_delay=6)
    model.step([(0,10.)])  # h1 forecast for target slot 1
    model.step([])
    assert len(model.states[1].residuals.chronological)==0
    model.step([(1,12.)])
    assert len(model.states[1].residuals.chronological)==1
    n=model.n
    with pytest.raises(ValueError,match="duplicate"):
        model.step([(1,12.)])
    assert model.n==n and len(model.states[1].residuals.chronological)==1


def test_future_and_expired_receipts_rejected_atomically():
    model=DelayedOnlineRaw(max_delay=2)
    for i in range(10):
        model.step([(i,float(i))])
    before=model.n
    for bad in ([(11,20.)],[(0,20.)],[(10,10.),(10,15.)]):
        with pytest.raises(ValueError):
            model.step(bad)
        assert model.n==before


def test_no_unbounded_iterable_is_consumed():
    model=DelayedOnlineRaw(max_delay=2)
    def unexpected():
        raise AssertionError("unbounded iterable must not be consumed")
        yield None
    with pytest.raises(ValueError,match="bounded list/tuple"):
        model.step(unexpected())
    with pytest.raises(ValueError,match="bounded list/tuple"):
        model.step([(0,1.)]*4)
    assert model.n==0


def test_bounded_pending_and_grid_after_missing_targets():
    model=DelayedOnlineRaw(max_delay=6)
    for i in range(2000):
        model.step([] if i%3 else [(i,float(i%24))])
    assert len(model.grid)<=24*7+8
    assert len(model.latest)<=25 and len(model.seen)<=7
    for h,state in model.states.items():
        assert len(state.pending)<=h+7
        assert len(state.residuals.ordered)<=96
