import numpy as np
import pytest
from scripts.genesis35_packed_telemetry import packed_words, packed_timeline


def test_exact_words_all_bits_and_missing_scope():
    x=np.asarray([0,0x0001000100ac,2**48-1,-1,2**48,12],np.int64)
    out,v=packed_words(x,[True,True,True,True,True,False])
    assert out.tolist()==[[0,0,0],[172,1,1],[65535,65535,65535],[-1,-1,-1],[-1,-1,-1],[-1,-1,-1]]
    assert v.tolist()==[True,True,True,False,False,False]
    with pytest.raises(ValueError): packed_words(x.astype(np.float32),np.ones(6,bool))


def test_observed_small_increment_lost_by_float32_and_reset_flag():
    x=np.array([2**32+1,2**32+2,2**32+1],np.int64)
    assert x.astype(np.float32)[0]==x.astype(np.float32)[1]
    t=packed_timeline(x,np.ones(3,bool),[0,0,0],[0,1,2])
    assert t.paired.tolist()==[False,True,True]
    assert t.changes.tolist()==[[0,0,0],[1,0,0],[-1,0,0]]
    assert t.decreased[2,0]


def test_no_loan_from_wrong_epoch_or_gap_or_unknown_profile():
    t=packed_timeline(np.array([1,2,3,4,5,6]),[True,True,True,False,True,True],[0,0,1,1,1,1],[0,2,1,2,3,4])
    assert t.paired.tolist()==[False,False,False,False,False,True]
    assert t.changes[-1].tolist()==[1,0,0]
    with pytest.raises(ValueError): packed_timeline([1,2],[True,True],[0,0],[0,0])


def test_literal_random_roundtrip_and_no_future_dependence():
    rng=np.random.default_rng(452)
    words=rng.integers(0,65536,(3000,3),dtype=np.int64)
    vals=words[:,0]+(words[:,1]<<16)+(words[:,2]<<32)
    out,valid=packed_words(vals,np.ones(len(vals),bool))
    np.testing.assert_array_equal(out,words); assert valid.all()
    t=packed_timeline(vals,np.ones(len(vals),bool),np.zeros(len(vals),int),np.arange(len(vals)))
    truncated=packed_timeline(vals[:129],np.ones(129,bool),np.zeros(129,int),np.arange(129))
    np.testing.assert_array_equal(t.changes[:129],truncated.changes)
