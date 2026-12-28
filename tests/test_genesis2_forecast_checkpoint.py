"""Numerical snapshot contracts; not predictive qualification."""
from copy import deepcopy
import json
import random

import pytest

from backend.evaluation.genesis2_forecast_checkpoint import (
    MAX_CHECKPOINT_BYTES, dump_checkpoint, load_checkpoint,
)
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw


def _stream(values, period=24, lower=0.0):
    m=StandaloneOnlineRaw(period=period,freeze_at=24,lower=lower)
    for y in values:
        m.update(y)
    return m


def _restore(blob, n, period=24, lower=0.0):
    return load_checkpoint(blob,expected_next_slot=n,period=period,lower=lower)


@pytest.mark.parametrize("period,lower", [(24,0.0),(168,None),(2,-1e100)])
def test_roundtrip_continuation_with_missingness_and_extremes(period,lower):
    rng=random.Random(1012)
    values=[None if i%11==0 or 190<=i<1500 else rng.choice([-1e100,1e100,0,7,123.25])
            for i in range(3000)]
    original=_stream([],period,lower)
    restored=_restore(dump_checkpoint(original),0,period,lower)
    for i,y in enumerate(values,1):
        assert restored.update(y)==original.update(y)
        if i in {1,20,100,191,400,1499,1500,1600,2999}:
            blob=dump_checkpoint(restored)
            assert len(blob)<=MAX_CHECKPOINT_BYTES
            restored=_restore(blob,i,period,lower)
            assert dump_checkpoint(restored)==blob
    assert dump_checkpoint(restored)==dump_checkpoint(original)


def test_detached_checkpoint_isolation_and_prefix_invariance():
    prefix=[float(i%24) for i in range(92)]
    original=_stream(prefix)
    checkpoint=dump_checkpoint(original)
    a,b=_restore(checkpoint,92),_restore(checkpoint,92)
    assert dump_checkpoint(a)==dump_checkpoint(b)==checkpoint
    for i in range(120):
        a.update(float(i+1000))
    for i in range(120):
        b.update(float(i-500))
    assert dump_checkpoint(a)!=dump_checkpoint(b)
    assert dump_checkpoint(original)==checkpoint
    assert dump_checkpoint(_stream(prefix))==checkpoint


@pytest.mark.parametrize("transform",[
    lambda d:d.update(version="invalid"),
    lambda d:d.update(n=999),
    lambda d:d.update(period=True),
    lambda d:d.update(last_slot=1000),
    lambda d:d.update(last=9999.),
    lambda d:d.update(values=d["values"]+[1.]),
    lambda d:d["history"].__setitem__(-1,42.),
    lambda d:d["horizons"][0]["weights"].__setitem__(0,True),
    lambda d:d["horizons"][0]["weights"].__setitem__(0,float("nan")),
    lambda d:d["horizons"][0]["residuals"].append(float("-inf")),
    lambda d:d["horizons"][0]["pending"][0].__setitem__(0,999),
    lambda d:d["horizons"][0]["pending"][0].__setitem__(2,0.),
    lambda d:d["horizons"][1]["pending"].append(deepcopy(d["horizons"][1]["pending"][0])),
    lambda d:d.update(unknown=3),
])
def test_invalid_checkpoint_shape_and_maturity_rejected(transform):
    original=_stream([float(i%24) for i in range(100)])
    document=json.loads(dump_checkpoint(original))
    transform(document)
    with pytest.raises(ValueError):
        _restore(json.dumps(document).encode(),100)


def test_encoding_bounds_clock_and_config_fail_closed():
    original=_stream([0.0,1.0])
    checkpoint=dump_checkpoint(original)
    for malformed in (b"x",b" "*(MAX_CHECKPOINT_BYTES+1),b'{"n":2,"n":2}',b'{"n":1e999}',
                      b"["*10000+b"]"*10000):
        with pytest.raises(ValueError):
            _restore(malformed,2)
    for kwargs in ({"n":1},{"n":2,"period":25},{"n":2,"lower":1.}):
        with pytest.raises(ValueError):
            _restore(checkpoint,**kwargs)
    with pytest.raises(ValueError):
        dump_checkpoint(StandaloneOnlineRaw(freeze_at=24,seasonal_naive=True))
