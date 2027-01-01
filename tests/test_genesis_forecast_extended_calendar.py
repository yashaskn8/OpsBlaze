"""Independent exact-lag invariant across long device histories and epoch boundaries."""
import numpy as np
import pytest
from scripts import genesis18_backblaze_fit as fit
from scripts.genesis22_forecast_continuous import cold_view
from scripts.genesis29_enriched_survival import extra_features, EXTRA


def long_panel(seed=173, days=50):
    rng=np.random.default_rng(seed)
    sn=np.repeat(np.arange(4,dtype=np.int32),days)
    day=np.tile(np.arange(days,dtype=np.int16),4)
    model=((sn==2)&(day>=35)).astype(np.int32)
    raw=np.exp(rng.uniform(.1,8,(len(day),11))).astype(np.float32)
    extra=np.exp(rng.uniform(.1,5,(len(day),len(EXTRA)))).astype(np.float32)
    keep=(rng.random(len(day))>.12)|(day==0)|(day==days-1)
    raw[rng.random(raw.shape)<.05]=-1
    extra[rng.random(extra.shape)<.05]=-1
    return dict(sn=sn[keep],day=day[keep],model=model[keep],raw=raw[keep],extra=extra[keep],cap=np.ones(keep.sum()),failure=np.zeros(keep.sum(),np.int8),days=days)


def literal_base(d,rows):
    out=np.zeros((len(rows),22),np.float32)
    ids=fit._index(d)[0]
    by={(int(ids[i]),int(d['day'][i])):i for i in range(len(ids))}
    for j,r in enumerate(rows):
        for a,lag in enumerate((1,3)):
            old=by.get((int(ids[r]),int(d['day'][r])-lag))
            if old is not None:
                present=(d['raw'][r]>=0)&(d['raw'][old]>=0)
                out[j,a*11:(a+1)*11]=np.where(present,np.log1p(np.maximum(d['raw'][r],0))-np.log1p(np.maximum(d['raw'][old],0)),0)
    return out


@pytest.mark.parametrize('days',[17,32,33,45,90,365])
def test_extended_history_exact_lags_oracle_and_no_cross_epoch(days):
    d=long_panel(days=days); rows=np.arange(len(d['day']))
    ids,_,keys=fit._index(d)
    assert np.all(np.diff(keys)>0)
    np.testing.assert_array_equal(fit.features(d,rows)[:,22:44],literal_base(d,rows))
    if days<=32:
        np.testing.assert_array_equal(keys,ids*32+d['day'])
    c=cold_view(d,days//2)
    assert np.all(np.diff(c['index'][2])>0)
    np.testing.assert_array_equal(fit.features(c,rows)[:,22:44],literal_base(c,rows))


def test_enriched_lag_availability_matches_literal_per_epoch_dates():
    d=long_panel(days=77); rows=np.arange(len(d['day'])); ids=fit._index(d)[0]
    by={(int(ids[i]),int(d['day'][i])):i for i in range(len(ids))}
    expected=np.zeros((len(rows),len(EXTRA),2),bool)
    for j,r in enumerate(rows):
        for a,lag in enumerate((1,3)):
            old=by.get((int(ids[r]),int(d['day'][r])-lag))
            if old is not None: expected[j,:,a]=(d['extra'][r]>=0)&(d['extra'][old]>=0)
    actual=extra_features(d,rows).reshape(len(rows),len(EXTRA),8)
    np.testing.assert_array_equal(actual[:,:,[3,5]],expected)


def test_large_epoch_keys_promote_before_overflow():
    ids=np.asarray([90_000_000,90_000_000,90_000_001],np.int32)
    day=np.asarray([0,400,0],np.int32)
    keys=fit._calendar_keys(ids,day)
    assert keys.dtype==np.int64
    assert keys.tolist()==[int(ids[i])*401+int(day[i]) for i in range(len(ids))]
    assert np.all(np.diff(keys)>0)
    with pytest.raises(ValueError,match='int64'):
        fit._calendar_keys(np.asarray([2**62],np.uint64),np.asarray([100],np.uint8))


def test_stride_at_int32_boundary_and_unrepresentable_calendar():
    d=np.asarray([0,2**31-1],np.int64)
    k=fit._calendar_keys(np.zeros(2,np.int32),d)
    assert k.dtype == np.int64 and k.tolist()==d.tolist()
    with pytest.raises(ValueError,match="int64"):
        fit._calendar_keys(np.zeros(1,np.int32),np.asarray([2**63-1],np.int64))
