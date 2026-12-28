"""Causal interval-expert controls (not accuracy evidence)."""
import random
from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster
from backend.evaluation.genesis2_phase_interval import PhaseIntervalForecaster


def test_fixed_point_raw_and_normalized_are_exact_and_state_bounded():
    rng=random.Random(57)
    frozen=AdaptiveForecaster(freeze_at=420)
    phase=PhaseIntervalForecaster(freeze_at=420)
    for i in range(2200):
        v=None if i%9==0 or 120<i<150 else (i%24)*100+rng.randrange(100)
        a,b=frozen.update(v),phase.update(v)
        assert set(a)==set(b)
        for h in a:
            assert a[h]["online_raw"]==b[h]["online_raw"]
            assert a[h]["online"]==b[h]["phase_normalized"]
            for p,lo,hi in b[h].values():
                if lo is not None:
                    assert 0<=lo<=p<=hi
    for h,s in phase.states.items():
        assert len(s.interval_pending)<=h
        assert len(s.normalized)<=96 and all(len(x)<=96 for x in s.phases)


def test_no_feedback_before_target_and_missing_never_updates():
    model=PhaseIntervalForecaster(freeze_at=24)
    model.update(10.)
    six=model.states[6]
    for i in range(1,6):
        model.update(100.+i)
        assert not six.normalized
    model.update(None)  # target slot6 of origin1 missing
    assert not six.normalized
    model.update(20.)  # target7 of origin2
    assert len(six.normalized)==1
