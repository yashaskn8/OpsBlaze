"""Missing and ambiguous producer observations remain unknown, never guessed."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_connectors import normalize_batch, sign_events_batch

NOW=datetime(2026,1,2,3,4,tzinfo=UTC)
SALT=b"connector-observation-control-key"


def event(kind,**kwargs):
    return normalize_batch(kind,[{"timestamp":NOW.isoformat(),"asset":"svc","event_id":"r",**kwargs}],
                           tenant="lab",source="sec",salt=SALT)[0]


@pytest.mark.parametrize("timestamp",[-1,float("nan"),"2026-01-02T03:04:00",None])
def test_bad_or_naive_time_rejected(timestamp):
    with pytest.raises(ValueError):
        event("firewall",timestamp=timestamp,action="allow")


def test_timestamp_ms_and_timezone_normalize_equal_without_guessing_explicit_ns():
    z=event("firewall",timestamp=int(NOW.timestamp()*1000),action="allow")
    t=event("firewall",timestamp=NOW.astimezone(UTC).isoformat(),action="allow")
    assert z.observed==t.observed==NOW
    nano=normalize_batch("otel_span",[{
        "start_time_unix_nano":"500000123","service_name":"svc","peer_service":"db","status":"OK"}],
        tenant="lab",source="sec",salt=SALT)[0]
    assert nano.observed==datetime(1970,1,1,tzinfo=UTC)+timedelta(milliseconds=500)


@pytest.mark.parametrize("value",[True,False,2.5,float("inf"),-1,2**54])
def test_numeric_count_contract_rejects_impossible_measurements(value):
    with pytest.raises(ValueError):
        event("waf_event",action="allow",requests=value)


@pytest.mark.parametrize("connector,record",[
    ("zeek_dns",{"ts":NOW.timestamp(),"id.orig_h":"10.0.0.1","id.resp_h":"10.0.0.2","query":"normal.example"}),
    ("dns",{"resolver":"resolver","query_len":5}),
    ("suricata_eve",{"event_type":"dns","src_ip":"10.0.0.1","dest_ip":"10.0.0.2","dns":{}}),
])
def test_absent_dns_response_is_unknown(connector,record):
    r=event(connector,**record)
    assert r.action=="query" and r.outcome=="unknown"


def test_observed_dns_failures_and_explicit_tunnel_leads_remain():
    assert event("zeek_dns",ts=NOW.timestamp(),**{"id.orig_h":"10.0.0.1","id.resp_h":"10.0.0.2"},
                 query="a.example",rcode_name="NXDOMAIN").outcome=="failure"
    assert event("dns",resolver="resolver",query_len=90).action=="tunnel_signal"
    assert event("dns",resolver="resolver",rcode="NOERROR").outcome=="success"
    r=event("suricata_eve",event_type="dns",src_ip="10.0.0.1",dest_ip="10.0.0.2",dns={"rcode":"NXDOMAIN"})
    assert r.action=="nxdomain" and r.outcome=="failure"


def test_zeek_connection_unknown_does_not_create_zero_telemetry():
    r=event("zeek_conn",ts=NOW.timestamp(),**{"id.orig_h":"10.0.0.1","id.resp_h":"10.0.0.2"})
    assert r.outcome=="unknown"
    assert r.latency_ms is r.loss_ratio is r.bytes_sent is None
    assert r.connections==1
    failed=event("zeek_conn",ts=NOW.timestamp(),**{"id.orig_h":"10.0.0.1","id.resp_h":"10.0.0.2"},
                 conn_state="REJ",orig_bytes=0,resp_bytes=0,missed_bytes=0,duration=.1)
    assert failed.outcome=="failure" and failed.bytes_sent==0 and failed.loss_ratio==0 and failed.latency_ms==100.


def test_netflow_unknown_loss_is_not_asserted_healthy():
    r=event("netflow",peer_asset="db")
    assert r.loss_ratio is None and r.bytes_sent is None and r.outcome=="unknown"
    assert event("netflow",peer_asset="db",loss_ratio=.2).outcome=="failure"
    assert event("netflow",peer_asset="db",packets=100,dropped_packets=0).loss_ratio==0
    assert event("netflow",peer_asset="db",ddos_flag=True).outcome=="failure"


def test_suricata_flow_count_not_packet_count_and_no_synthetic_peer():
    r=event("suricata_eve",event_type="flow",src_ip="203.0.113.5",dest_ip="192.0.2.4",
            flow={"bytes_toserver":44,"pkts_toserver":15})
    assert (r.bytes_sent,r.connections,r.outcome)==(44,1,"unknown")
    with pytest.raises(ValueError):
        event("suricata_eve",event_type="flow",flow={"bytes_toserver":44})


def test_suricata_unknown_alert_does_not_invent_action_or_severity():
    with pytest.raises(ValueError):
        event("suricata_eve",event_type="alert",src_ip="203.0.113.5",dest_ip="192.0.2.4")
    r=event("suricata_eve",event_type="alert",src_ip="203.0.113.5",dest_ip="192.0.2.4",alert={"action":"allowed"})
    assert (r.action,r.outcome,r.severity)==("allow","unknown",None)
    r=event("suricata_eve",event_type="alert",src_ip="203.0.113.5",dest_ip="192.0.2.4",alert={"action":"blocked","severity":4})
    assert (r.action,r.outcome,r.severity)==("deny","failure",2)


def test_missing_mitigation_state_is_not_active_ddos_alert():
    r=event("ddos_mitigation",target_service="edge",drop_ratio=.1)
    assert (r.action,r.outcome)==("flow","unknown")
    active=event("ddos_mitigation",target_service="edge",state="active",packets_per_sec=100000,bytes_dropped=24000,drop_ratio=.9)
    assert active.action=="ddos_signal" and active.connections is active.bytes_sent is None
    assert active.packets_per_second==100000 and active.bytes_dropped==24000
    rate_only=event("ddos_mitigation",target_service="edge",state="active",packets_per_sec=100000)
    assert rate_only.action=="ddos_signal" and rate_only.packets_per_second==100000
    passive=event("ddos_mitigation",target_service="edge",packets_per_sec=120000,bytes_dropped=9000000)
    assert (passive.action,passive.outcome)==("ddos_signal","unknown")
    assert passive.packets_per_second==120000 and passive.bytes_dropped==9000000
    assert passive.connections is passive.bytes_sent is None


def test_batch_validation_and_signing_bounds():
    for records,salt in [([],SALT),([None],SALT),([{}],b"x"),([{}]*501,SALT)]:
        with pytest.raises(ValueError):
            normalize_batch("firewall",records,tenant="t",source="sec",salt=salt)
    with pytest.raises(ValueError):
        sign_events_batch([],Ed25519PrivateKey.generate())


def test_identifier_and_timestamp_roundtrip_and_privacy_without_raw_record_id_echo():
    from backend.security_connectors import normalize_firewall_log
    from backend.security_ingest import canonical

    # Explicit aware datetimes and ISO-Z strings are actual supported exporter inputs.
    a=event("firewall",timestamp=NOW,action="allow",event_id="private / record")
    b=event("firewall",timestamp=NOW.isoformat().replace("+00:00","Z"),action="allow",event_id="private / record")
    assert a.event_id==b.event_id and a.observed==b.observed==NOW
    assert b"private / record" not in canonical(a)
    with pytest.raises(ValueError,match="naive"):
        event("firewall",timestamp=NOW.replace(tzinfo=None),action="allow")
    with pytest.raises(ValueError,match="identifier"):
        event("firewall",asset=None,action="allow")
    with pytest.raises(ValueError,match="nanosecond"):
        normalize_batch("otel_span",[{"start_time_unix_nano":-2,"service_name":"svc","peer_service":"db","status":"OK"}],
                        tenant="lab",source="sec",salt=SALT)
    raw={"timestamp":NOW.isoformat(),"gateway":"gw","action":"allow","client_ip":"192.0.2.12"}
    x=normalize_firewall_log(raw,tenant="lab",source="sec",salt=SALT)
    y=normalize_firewall_log(dict(reversed(list(raw.items()))),tenant="lab",source="sec",salt=SALT)
    assert x.event_id==y.event_id and b"192.0.2.12" not in canonical(x)
    with pytest.raises(ValueError,match="numeric"):
        event("netflow",peer_asset="db",rtt_ms="20")


def test_connector_explicit_state_matrix_preserves_unknown_and_supported_categories():
    with pytest.raises(ValueError,match="unsupported"):
        event("suricata_eve",event_type="nonsense")
    with pytest.raises(ValueError,match="unsupported"):
        event("idp_audit",event_type="nonsense")
    mfa=event("idp_audit",event_type="mfa_challenge",principal="private-principal",outcome="failure")
    assert mfa.action=="mfa_challenge" and mfa.outcome=="failure" and mfa.principal_hash!="private-principal"
    assert event("idp_audit",event_type="token_revoke",outcome="success").action=="token_revoke"
    with pytest.raises(ValueError,match="severity"):
        event("edr_alert",category="file_integrity")
    normal=event("edr_alert",category="unrecognized",severity=0,outcome="unrecognized")
    assert (normal.action,normal.outcome,normal.severity)==("alert","unknown",0)
    assert event("edr_alert",category="fim",severity=6).action=="file_integrity"
    assert event("prometheus",state="firing",error_rate=.6).outcome=="failure"
    assert event("api_gateway_audit",status_code=429).action=="rate_limit"
    assert event("api_gateway_audit",status_code=204).outcome=="success"
    assert event("api_gateway_audit",status_code=500).outcome=="failure"


@pytest.mark.parametrize(("platform","verb","expected"),[
    ("kubernetes","exec","pod_exec"),("kubernetes","rollout","deployment_change"),
    ("kubernetes","create","audit"),("cloud","iam","iam_change"),
    ("cloud","security_group","config_change"),("cloud","read","audit")])
def test_kubernetes_cloud_audit_categories_with_explicit_outcome(platform,verb,expected):
    r=event("k8s_cloud_audit",platform=platform,verb=verb,outcome="failure",
            principal="opaque-principal",cluster="cluster",namespace="namespace",change_id="chg")
    assert (r.kind,r.action,r.outcome)==(platform,expected,"failure")
    assert r.principal_hash!="opaque-principal"
    unknown=event("k8s_cloud_audit",platform=platform,verb=verb)
    assert unknown.outcome=="unknown"


def test_explicit_firewall_denial_and_invalid_transport_shape():
    denied=event("firewall",action="deny",status_code=403,protocol="tcp",client_ip="192.0.2.4")
    assert (denied.action,denied.outcome,denied.status_code)==("deny","failure",403)
    assert denied.peer is not None and denied.peer!="192.0.2.4"
