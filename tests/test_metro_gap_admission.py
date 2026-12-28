"""Observed-bin segmentation controls, not field labels or detection efficacy."""
import numpy as np
import pytest

from scripts.predict_genesis2_metro_confirmation import fit_span, segmented_scores


def test_missing_bins_never_bridge_states_or_create_observations():
    raw=np.array([[2.,3.],[3.,np.nan],[np.nan,np.nan],[5.,np.nan],[6.,2.]])
    mask=np.isfinite(raw)
    seen=[]
    def score(values):
        seen.append(values.copy())
        return np.arange(1,len(values)+1,dtype=float)
    result=segmented_scores(score,raw,mask,np.array([1.,1.]))
    np.testing.assert_array_equal(result,[1.,2.,0.,1.,2.])
    np.testing.assert_array_equal(seen[0],[[2.,3.],[3.,3.]])
    np.testing.assert_array_equal(seen[1],[[5.,1.],[6.,2.]])


def test_fit_span_selects_longest_complete_run_earliest_tie_and_no_fake_adjacency():
    mask=np.ones((500,3),dtype=bool)
    mask[200:220]=False
    mask[420:]=False
    assert fit_span(mask)==(0,200)
    mask[50:150]=False;mask[250:380]=False
    with pytest.raises(ValueError,match="adequate"):
        fit_span(mask)
