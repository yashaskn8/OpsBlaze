"""Read-only API classification contracts using owned local typed observations."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.security_app_finance import (
    ApplicationApiObservation,
    analyze_application_api_security,
)
from backend.security_ingest import SecurityEventV2

T = datetime(2025, 1, 1, tzinfo=UTC)


def api(i, service="alpha", **fields):
    kwargs = {
        "tenant": "sample",
        "event_id": f"api{i}",
        "service": service,
        "endpoint_class": "standard",
        "method": "GET",
        "status_code": 200,
        "principal_hash": "person",
        "session_id": "s",
        "source_ip_hash": "peer",
        "latency_ms": 10.0,
        "observed_at": T + timedelta(seconds=i),
        "authz_decision": "allow",
    }
    return ApplicationApiObservation(**(kwargs | fields))


def analyze(rows, events=None):
    return analyze_application_api_security(
        tenant="sample",
        investigation_id="fixture",
        events=events or [],
        api_observations=rows,
    )


def signals(payload):
    return {r for f in payload["findings"] for r in f["signals"]}


def test_refused_sensitive_request_is_not_evidence_of_access_or_policy_failure():
    row = api(1, endpoint_class="admin", status_code=403, authz_decision="deny")
    out, _ = analyze([row])
    assert not signals(out) and not out["effect_authorized"]
    out, _ = analyze([row] * 8)
    assert not signals(out) and out["api_records_evaluated"] == 1


def test_many_distinct_denials_do_not_become_policy_violations():
    rows = [api(i, status_code=403, authz_decision="deny") for i in range(4)]
    out, _ = analyze(rows)
    assert signals(out) == {"abnormal_api_usage"}


def test_positive_policy_assessment_is_bound_to_actual_service_and_cited():
    rows = [
        api(0, service="alpha"),
        api(
            1,
            service="omega",
            endpoint_class="admin",
            authz_decision="policy_violation",
        ),
    ]
    out, agent = analyze(rows)
    assert {f["asset"] for f in out["findings"]} == {"omega"}
    assert {
        "authorization_policy_violation",
        "unexpected_sensitive_resource_access",
    } <= signals(out)
    assert agent.input_evidence_refs == ("api:alpha:api0", "api:omega:api1")
    assert out["findings"][0]["citations"] == ["api:omega:api1"]


def test_operational_outage_not_promoted_by_ordinary_denial():
    rows = [api(i, status_code=503) for i in range(5)] + [
        api(5, status_code=401, authz_decision="deny")
    ]
    out, _ = analyze(rows)
    availability = [
        f for f in out["findings"] if "api_availability_risk" in f["signals"]
    ]
    assert (
        len(availability) == 1 and availability[0]["category"] == "operational_failure"
    )


def test_distinct_denied_objects_on_one_service_are_required_for_enumeration_cue():
    rows = [api(i, object_id_hash=f"x{i}", endpoint_class="admin") for i in range(5)]
    rows += [
        api(6 + i, service="beta", status_code=403, authz_decision="deny")
        for i in range(2)
    ]
    assert "bola_object_enumeration_indicator" not in signals(analyze(rows)[0])
    evidence = [
        api(
            i,
            object_id_hash=f"x{i}",
            endpoint_class="admin",
            status_code=403,
            authz_decision="deny",
        )
        for i in range(5)
    ]
    assert "bola_object_enumeration_indicator" in signals(analyze(evidence)[0])


def test_structured_coverage_does_not_duplicate_edge_gateway_signal():
    events = [
        SecurityEventV2(
            version=2,
            tenant="sample",
            source="firewall",
            event_id=f"w{i}",
            asset="alpha",
            kind="firewall",
            observed=T + timedelta(seconds=i),
            action="deny",
            outcome="failure",
        )
        for i in range(3)
    ]
    assert "abnormal_api_usage" in signals(analyze([], events)[0])
    assert "abnormal_api_usage" not in signals(analyze([api(1)], events)[0])


def test_reference_conflict_rejected_in_either_order():
    evt = api(1)
    for copy in [
        evt.model_copy(update={"authz_decision": "policy_violation"}),
        evt.model_copy(update={"object_id_hash": "different"}),
    ]:
        with pytest.raises(ValueError, match="conflicting"):
            analyze([evt, copy])
        with pytest.raises(ValueError, match="conflicting"):
            analyze([copy, evt])


def test_nearest_rank_p95_no_false_latency_risk_at_twenty_observations():
    rows = [api(i) for i in range(19)] + [api(19, latency_ms=2000.0)]
    assert "api_availability_risk" not in signals(analyze(rows)[0])
