"""Read-only source-format semantics; missing/invalid is never asserted success or failure."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.security_connectors import normalize_batch
from backend.security_ingest import canonical

NOW=datetime(2026,3,2,12,tzinfo=UTC)
SALT=b"connector-semantics-control-key"


def event(kind, **attrs):
    return normalize_batch(kind,[{"timestamp":NOW.isoformat(),"asset":"svc","event_id":"receipt",**attrs}],
                           tenant="lab",source="connector",salt=SALT)[0]


@pytest.mark.parametrize("value",["false","true",0,1,[],{}])
@pytest.mark.parametrize(("kind","field"),[("data_access_audit","authorized"),("sbom_advisory","known_exploited")])
def test_nonboolean_authority_or_exploitation_flag_is_invalid(kind,field,value):
    with pytest.raises(ValueError,match="boolean"):
        event(kind,**{field:value})


@pytest.mark.parametrize("flag",[False,True,None])
def test_access_audit_does_not_claim_missing_authorization(flag):
    kwargs={} if flag is None else {"authorized":flag}
    result=event("data_access_audit",**kwargs,principal="private-person@example.invalid")
    expected={False:("policy_violation","failure"),True:("audit","success"),None:("audit","unknown")}[flag]
    assert (result.action,result.outcome)==expected
    assert b"private-person" not in canonical(result)


def test_explicit_gateway_denial_wins_over_request_status():
    r=event("api_gateway_audit",status_code=200,authz_decision="deny")
    assert (r.action,r.outcome,r.status_code)==("deny","failure",200)


def test_gateway_auth_only_does_not_invent_http_200_or_request_success():
    r=event("api_gateway_audit",authz_decision="allow")
    assert (r.action,r.outcome,r.status_code)==("allow","unknown",None)
    with pytest.raises(ValueError):
        event("api_gateway_audit")
    with pytest.raises(ValueError):
        event("api_gateway_audit",status_code=200,authz_decision="malformed")


@pytest.mark.parametrize(("status","code","expected"),[
    (None,None,"unknown"),("UNSET",None,"unknown"),("STATUS_CODE_UNSET",None,"unknown"),
    ("STATUS_CODE_ERROR",None,"failure"),("STATUS_CODE_OK",None,"success"),
    ("UNSET",503,"failure"),(None,204,"success"),("UNSET",404,"unknown")])
def test_span_status_preserves_unset_and_explicit_observed_states(status,code,expected):
    obs=event("otel_span",service_name="svc",peer_service="db",status=status,http_status_code=code)
    assert obs.outcome==expected


def test_explicit_otel_nanos_do_not_use_numeric_magnitude_guess():
    obs=normalize_batch("otel_span",[{"start_time_unix_nano":500_000_000,
        "service_name":"svc","peer_service":"db","status":"OK"}],
        tenant="lab",source="otel",salt=SALT)[0]
    assert obs.observed==datetime(1970,1,1,tzinfo=UTC)+timedelta(milliseconds=500)


def test_missing_alert_state_is_not_a_firing_failure():
    assert event("prometheus",cpu_ratio=.2).outcome=="unknown"
    r=event("prometheus",cpu_ratio=.95)
    assert (r.action,r.outcome)==("saturation","failure")
    assert event("prometheus",state="resolved",cpu_ratio=.2).outcome=="success"


def test_missing_or_unsupported_firewall_actions_do_not_manufacture_denials():
    for connector in ("firewall","waf_event"):
        for kwargs in ({},{"action":"unrecognized"}):
            with pytest.raises(ValueError):
                event(connector,**kwargs)
    assert event("waf_event",action="blocked").outcome=="failure"
    assert event("waf_event",action="allow").outcome=="success"


def test_absent_financial_status_unknown_not_success():
    assert event("financial_txn_audit").outcome=="unknown"
    assert event("financial_txn_audit",status="mismatch").outcome=="failure"
    assert event("financial_txn_audit",status="ok").outcome=="success"


def test_low_information_load_balancer_does_not_invent_recovery():
    r=event("load_balancer",latency_ms=20.)
    assert (r.action,r.outcome)==("degradation","unknown")
    assert event("load_balancer",status_code=200).outcome=="success"
    assert event("load_balancer",status_code=503).outcome=="failure"


@pytest.mark.parametrize("kind,extras",[
    ("netflow",{"peer_asset":"peer","rtt_ms":10**400}),
    ("firewall",{"action":"deny","timestamp":10**400}),
    ("firewall",{"action":"deny","timestamp":10**25}),
])
def test_unrepresentable_telemetry_uses_normal_validation_error(kind,extras):
    with pytest.raises(ValueError):
        event(kind,**extras)
