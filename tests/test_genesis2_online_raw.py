"""Differential controls on bounded streams, not population accuracy claims."""
from collections import deque
import math
import random

import pytest

from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster, WINDOW, _quantile
from backend.evaluation.genesis2_online_raw import RawResidualRank, StandaloneOnlineRaw


@pytest.mark.parametrize("period", [2,24,48,168])
def test_standalone_reproduces_frozen_online_arm(period):
    randomizer=random.Random(711)
    full=AdaptiveForecaster(period=period,freeze_at=320)
    one=StandaloneOnlineRaw(period=period,freeze_at=320)
    for i in range(2400):
        val=(math.sin(2*math.pi*i/period)+2)*100 + randomizer.randrange(10)
        if i%5==0 or 200<i<240:
            val=None
        a,b=full.update(val),one.update(val)
        expected={h:{"online_raw":m["online_raw"]} for h,m in a.items()}
        assert expected==b
    for h in one.states:
        s=one.states[h]
        assert len(s.pending)<=h
        assert len(s.residuals.ordered)<=WINDOW
        assert len(s.residuals.chronological)<=WINDOW
        assert s.online==full.states[h].online


def test_rank_equals_sort_even_with_duplicate_evictions():
    rng=random.Random(9)
    rank=RawResidualRank()
    reference=deque(maxlen=WINDOW)
    for i in range(1000):
        v=float(rng.randrange(0,8))
        reference.append(v)
        rank.observe(v)
        assert rank.ordered==sorted(reference)
        if i>=23:
            q=_quantile(reference,0.10)
            assert rank.interval(10.,0.)==(max(10.-q,0.),10.+q)
        else:
            assert rank.interval(10.,0.)==(None,None)


def test_seasonal_naive_returns_exact_target_lag_after_warmup():
    values=[float(i+100) for i in range(200)]
    model=StandaloneOnlineRaw(freeze_at=100,seasonal_naive=True)
    for i,v in enumerate(values):
        out=model.update(v)
        if i>=30:
            for h,p in out.items():
                assert p["seasonal_naive"][0]==values[i+h-24]
