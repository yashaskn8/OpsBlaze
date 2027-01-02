"""Anomaly measurements cannot drop input rows or turn unknown truth into positives."""
import math

import numpy as np
import pytest

from backend.timeseries_intelligence import (
    _buffered_labels,
    _nab_grid_operating_point,
    compute_linear_range_vus_pr,
    compute_tsbad_range_vus_pr,
    compute_vus_pr,
    run_nab_streaming_tsbad_evaluation,
)


@pytest.mark.parametrize("metric",[compute_vus_pr,compute_linear_range_vus_pr,compute_tsbad_range_vus_pr])
@pytest.mark.parametrize("unknown",[np.nan,-1.,.5,np.inf,2.])
def test_metric_rejects_missing_or_nonbinary_truth(metric,unknown):
    truth=np.zeros(60);truth[48:54]=1.;truth[30]=unknown
    with pytest.raises(ValueError,match="truth"):
        metric(truth,np.arange(60,dtype=float))


@pytest.mark.parametrize("metric",[compute_vus_pr,compute_linear_range_vus_pr,compute_tsbad_range_vus_pr])
@pytest.mark.parametrize("scores",[
    np.ones(59), np.ones(61), np.zeros((60,1)), np.full(60,np.nan),
    np.full(60,np.inf), np.array(["1"]*60),
])
def test_metrics_reject_invalid_measurement_vectors(metric,scores):
    truth=np.zeros(60);truth[48:54]=1.
    with pytest.raises(ValueError):
        metric(truth,scores)


@pytest.mark.parametrize("cohort",["validation","evaluation"])
@pytest.mark.parametrize("length",[54,61])
def test_custom_scorer_does_not_define_truth_population(cohort,length):
    # Same disclosed 60-sample flat fixture already used by
    # test_nab_evaluation_integrity. All truth intervals fit a truncated 54
    # vector so the old bug cannot be caught by interval validation alone.
    base={"series_id":"val","values":[1.]*60,"anomaly_windows_idx":[(48,53)]}
    held=base|{"series_id":"held"}
    bad_values=base["values"] if cohort=="validation" else held["values"]
    # Distinguish evaluation call while preserving full source values.
    count=0
    def scorer(values):
        nonlocal count
        assert len(values)==len(bad_values)
        count+=1
        if count==(1 if cohort=="validation" else 2):
            return np.zeros(length)
        return np.zeros(len(values))
    with pytest.raises(ValueError,match="aligned"):
        run_nab_streaming_tsbad_evaluation([base],[held],scorer=scorer)


def test_missing_scores_on_negative_only_stream_are_not_true_negatives():
    val={"series_id":"val","values":[1.]*60,"anomaly_windows_idx":[(48,53)]}
    negative={"series_id":"held-neg","values":[1.]*60,"anomaly_windows_idx":[]}
    count=0
    def scorer(values):
        nonlocal count
        count+=1
        return np.zeros(len(values)) if count==1 else np.full(len(values),np.nan)
    with pytest.raises(ValueError,match="finite"):
        run_nab_streaming_tsbad_evaluation([val],[negative],scorer=scorer)


def test_missing_input_does_not_bypass_measurement_checks_with_custom_scorer():
    val={"series_id":"val","values":[1.]*60,"anomaly_windows_idx":[(48,53)]}
    neg={"series_id":"neg","values":[np.nan]*60,"anomaly_windows_idx":[]}
    with pytest.raises(ValueError,match="finite"):
        run_nab_streaming_tsbad_evaluation([val],[neg],scorer=lambda x:np.zeros(len(x)))


def test_invalid_calibration_axis_and_score_populations_fail_closed():
    val={"series_id":"val","values":[1.]*60,"anomaly_windows_idx":[(48,53)]}
    h=val|{"series_id":"held"}
    with pytest.raises(ValueError,match="event-time"):
        run_nab_streaming_tsbad_evaluation([val|{"timestamps_unix_seconds":[0]}],[h])
    with pytest.raises(ValueError,match="aligned"):
        _nab_grid_operating_point(np.array([0,1]), np.ones(1))


def _reference_buffered(y,buf):
    out=y.astype(float)
    if buf<=0:
        return out
    idx=np.flatnonzero(y)
    for i in np.flatnonzero(~y.astype(bool)):
        if not len(idx): continue
        d=int(np.min(np.abs(idx-i)))
        if d<=buf:
            out[i]=math.sqrt(max(0.,1.-(d/(buf+1.))**2))
    return out


@pytest.mark.parametrize("y",[
    np.zeros(100,dtype=bool),
    np.ones(100,dtype=bool),
    np.array([1]+[0]*98+[1],dtype=bool),
    np.isin(np.arange(100),[15,16,17,22,50,99]),
    np.random.default_rng(41).random(1000)>.97,
])
@pytest.mark.parametrize("buffer",[0,1,2,10,101])
def test_vectorized_buffer_preserves_scalar_nearest_positive(y,buffer):
    np.testing.assert_allclose(_buffered_labels(y,buffer),_reference_buffered(y,buffer),rtol=2e-15,atol=2e-15)


def test_valid_original_population_and_counts_preserved():
    series={"values":[1.]*60,"anomaly_windows_idx":[(48,53)]}
    r=run_nab_streaming_tsbad_evaluation([series|{"series_id":"val"}],[series|{"series_id":"held"}])
    assert r["unadjusted_point_metrics"]["tn"]==54
    assert r["unadjusted_point_metrics"]["fn"]==6
    assert r["streams"][0]["n_points"]==60
    assert r["calibration_status"]=="abstain_no_feasible_positive_alert"
