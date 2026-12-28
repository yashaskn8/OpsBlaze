"""Malformed legacy trace status tokens are unknown, never causal evidence."""


import pytest

from backend.evaluation.enriched_rca_features import extract_enriched_trace_features


def score_status(status):
    rows=[("trace","span",None,"svc","op",1.0,1000.0,status)]
    got=extract_enriched_trace_features(rows,inject_time=0)
    return got["status_code_coverage"],got["service_stats"]["svc"]["post_errors"]


@pytest.mark.parametrize("status",[True,False,200.5,500.9,"500.9",float("inf"),"-inf","1e400",10**400])
def test_invalid_status_never_creates_error_or_success_observation(status):
    coverage,errors=score_status(status)
    assert coverage==0
    assert errors==0


@pytest.mark.parametrize("status,errors",[(200,0),("200.0",0),(500,1),("500.0",1),("ERROR",1),("OK",0)])
def test_valid_historical_integral_or_explicit_status_preserved(status,errors):
    covered,got=score_status(status)
    assert covered==1.0
    assert got==errors


def test_missing_status_and_nan_are_explicitly_unknown():
    for status in [None,"",float("nan"),"unknown"]:
        assert score_status(status)==(0.0,0)


@pytest.mark.parametrize("ambiguous,legacy_errors",[("UNSET",0),(0,0),(1,1),(2,1),(16,1)])
def test_historical_untyped_conventions_are_not_strict_observed_status(ambiguous,legacy_errors):
    from backend.evaluation.enriched_rca_features import extract_observed_trace_features
    assert score_status(ambiguous)==(1.0,legacy_errors)
    observed=extract_observed_trace_features(
        [("trace","span",None,"svc","op",1.0,1000.0,ambiguous)],
        inject_time=0,
    )
    assert observed["status_code_coverage"]==0
    assert observed["service_stats"]["svc"]["post_errors"]==0
