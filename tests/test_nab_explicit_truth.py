"""Missing source labels cannot silently become known-negative telemetry."""
import numpy as np
import pytest

from backend.timeseries_intelligence import run_nab_streaming_tsbad_evaluation


_MISSING = object()


def _stream(series_id, windows):
    out = {"series_id": series_id, "values": [1.] * 60}
    if windows is not _MISSING:
        out["anomaly_windows_idx"] = windows
    return out


def _score(values):
    out = np.zeros(len(values))
    out[48:54] = 8.
    return out


@pytest.mark.parametrize("cohort", ["validation", "evaluation"])
@pytest.mark.parametrize(
    "windows",
    [_MISSING, None, False, 0, "", {}, True, "abc", np.array([])],
    ids=["missing", "null", "false", "zero", "empty-string", "empty-map",
         "true", "text", "empty-array"],
)
def test_unknown_truth_rejected_before_scoring_affected_stream(cohort, windows):
    val = _stream("val", [(48, 53)])
    held = _stream("held", [(48, 53)])
    calls = []

    def scorer(values):
        calls.append(len(values))
        return _score(values)

    if cohort == "validation":
        val = _stream("val", windows)
    else:
        held = _stream("held", windows)
    with pytest.raises(ValueError, match="explicit anomaly windows"):
        run_nab_streaming_tsbad_evaluation([val], [held], scorer=scorer)
    assert len(calls) == (0 if cohort == "validation" else 1)


@pytest.mark.parametrize("windows", [[(48, 53)], ((48, 53),)])
def test_explicit_labelled_windows_preserve_counts_and_scope(windows):
    val = _stream("val", windows)
    held = _stream("held", windows)
    result = run_nab_streaming_tsbad_evaluation([val], [held], scorer=_score)
    assert result["unadjusted_point_metrics"]["tp"] == 6
    assert result["unadjusted_point_metrics"]["fn"] == 0
    assert result["event_level_metrics"]["event_tp"] == 1
    assert result["event_level_metrics"]["event_fp"] == 0
    assert result["anomaly_truth_policy"] == "explicit_closed_index_windows"
    assert result["event_alert_source"] == "rising_edges_of_thresholded_point_scores"
    assert result["detection_latency_scope"] == "conditional_on_matched_new_alert_starts_only"
    assert result["detection_latency_matched_events"] == 1


@pytest.mark.parametrize("windows", [[], ()])
def test_explicit_empty_truth_remains_known_negative(windows):
    val = _stream("val", [(48, 53)])
    held = _stream("held", windows)
    result = run_nab_streaming_tsbad_evaluation([val], [held], scorer=_score)
    assert result["unadjusted_point_metrics"]["tn"] == 54
    assert result["unadjusted_point_metrics"]["fp"] == 6
    assert result["event_level_metrics"]["event_tp"] == 0
    assert result["event_level_metrics"]["event_fp"] == 1
    assert result["detection_latency_matched_events"] == 0
    assert result["pr_auc_eligible_streams"] == 0
