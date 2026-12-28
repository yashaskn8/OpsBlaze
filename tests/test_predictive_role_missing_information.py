"""Mixed coverage must reach the real independent review, not disappear."""
from datetime import UTC,datetime,timedelta

from backend.collaborative_intelligence import (EvidenceGraph,forecast_observable_escalation,
                                               run_adversarial_verification)
from backend.security_ingest import SecurityEventV2

NOW=datetime(2026,1,1,tzinfo=UTC)
ARGS={"tenant":"lab","investigation_id":"forecast-partial","until":NOW}


def _event(i,asset,slot):
    return SecurityEventV2(version=2,tenant="lab",source="metrics",asset=asset,event_id=str(i),
                           kind="metric",observed=NOW-timedelta(seconds=(47-slot)*300+1),
                           action="degradation",outcome="failure")


def _review(out):
    graph=EvidenceGraph(tenant="lab",investigation_id=ARGS["investigation_id"])
    report,_=run_adversarial_verification(
        tenant="lab",investigation_id=ARGS["investigation_id"],agent_outputs={"predictive_intelligence":out},
        evidence_graph=graph,telemetry_integrity={},recommendations=[],
    )
    return report["challenges"]


def test_dense_and_sparse_series_keep_supported_output_and_surface_missing_evidence():
    dense=[_event(i,"dense",i) for i in range(48)]
    only,_=forecast_observable_escalation(**ARGS,events=dense)
    mixed,out=forecast_observable_escalation(**ARGS,events=dense+[_event("sparse","sparse",47)])
    assert mixed["dense:metrics"]==only["dense:metrics"]
    assert mixed["sparse:metrics"]["records"]["state"]=="insufficient_data"
    assert out.execution_status=="completed" and out.confidence==.8
    assert "insufficient_observed_forecast_windows" in out.missing_information
    assert any(c["challenge_type"]=="overconfidence_under_incomplete_evidence" for c in _review(out))


def test_partial_horizon_missing_information_is_not_an_all_horizon_answer():
    events=[_event(i,"stale",i) for i in range(37)]
    data,out=forecast_observable_escalation(**ARGS,events=events)
    records=data["stale:metrics"]["records"]
    assert records["state"]=="empirical"
    assert 6 in records["unscored_horizons"]
    assert out.execution_status=="completed" and out.confidence==.8
    assert "unscored_forecast_horizons" in out.missing_information
    assert any(c["challenge_type"]=="overconfidence_under_incomplete_evidence" for c in _review(out))


def test_all_dense_retains_role_answer_and_no_missing_information_challenge():
    _,out=forecast_observable_escalation(**ARGS,events=[_event(i,"dense",i) for i in range(48)])
    assert out.execution_status=="completed" and out.confidence==.8
    assert out.missing_information==()
    assert "role_confidence_is_heuristic_not_calibrated_prediction_probability" in out.confidence_limitations
    assert _review(out)==[]
