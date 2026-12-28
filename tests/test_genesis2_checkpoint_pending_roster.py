"""Reconstructible issued-target promises must match the retained calendar."""
import json

import pytest

from backend.evaluation.genesis2_forecast_checkpoint import dump_checkpoint,load_checkpoint
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw


def _checkpoint(values):
    m=StandaloneOnlineRaw(freeze_at=24)
    for y in values:
        m.update(y)
    return m,json.loads(dump_checkpoint(m))


def _load(document):
    return load_checkpoint(json.dumps(document).encode(),expected_next_slot=document["n"],period=24,lower=0.0)


def test_reject_fabricated_pending_target_after_long_stale_gap():
    _,document=_checkpoint([10.0]+[None]*30)
    assert document["horizons"][0]["pending"]==[]
    document["horizons"][0]["pending"]=[[31,[10.0]*5,1.0,10.0]]
    with pytest.raises(ValueError,match="pending target roster"):
        _load(document)


def test_reject_omitted_issued_prediction_even_if_types_and_remaining_order_valid():
    _,document=_checkpoint([float(i) for i in range(100)])
    assert len(document["horizons"][2]["pending"])==6
    document["horizons"][2]["pending"].pop(0)
    with pytest.raises(ValueError,match="pending target roster"):
        _load(document)


@pytest.mark.parametrize("gap",[0,1,6,7,8,9,12,30,200])
def test_valid_mixed_pending_roster_roundtrip(gap):
    m,d=_checkpoint([float(i%24) for i in range(210)]+[None]*gap)
    restored=_load(d)
    assert dump_checkpoint(restored)==dump_checkpoint(m)
    for x in (None,50.0,51.0,None,52.0):
        assert restored.update(x)==m.update(x)
