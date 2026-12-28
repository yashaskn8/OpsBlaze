"""Per-source measured field support for local network intelligence, not efficacy."""
from datetime import UTC, datetime, timedelta

from backend.security_infra_data import analyze_network_domain
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin

NOW=datetime(2026,1,5,12,tzinfo=UTC)
TENANT="volume-lab"


def event(i,minutes,*,byte=None,conn=None,loss=None,action="flow",kind="network",peer="peer",outcome="unknown"):
    return SecurityEventV2(version=2,tenant=TENANT,source="net",event_id=f"r-{i}",
                           asset="svc",kind=kind,action=action,outcome=outcome,peer=peer,
                           observed=NOW-timedelta(minutes=minutes),bytes_sent=byte,connections=conn,
                           loss_ratio=loss,latency_ms=15.)


def history(byte=None,conn=None):
    return [event(i,b+t*.1,byte=byte,conn=conn,loss=0.) for i,(b,t) in
            enumerate((b,t) for b in (8,13,18) for t in (0,1))]


def analyze(rows,graph=None):
    report,out=analyze_network_domain(tenant=TENANT,investigation_id="inv-volume-lab",
                                      events=rows,until=NOW,graph=graph)
    assert not report["effect_authorized"] and not out.effect_authorized
    return {s for v in report["signals"] for s in v["signals"]},out


def test_unmeasured_historical_bytes_or_connection_counts_are_not_zero_baselines():
    historical=history()
    signals,out=analyze([*historical,event(50,1,byte=1_000_000,conn=100)])
    assert not {"abnormal_traffic_volume","abnormal_data_movement","ddos_indication"} & signals
    assert "network_volume_reference_incomplete" in out.confidence_limitations


def test_explicit_measured_zero_history_supports_real_deviation():
    signals,out=analyze([*history(0,0),event(50,1,byte=1_000_000,conn=100)])
    assert {"abnormal_traffic_volume","abnormal_data_movement","ddos_indication"} <= signals
    assert not out.effect_authorized


def test_one_channel_missing_does_not_suppress_another_valid_measured_signal():
    signals,_=analyze([*history(None,0),event(50,1,byte=1_000_000,conn=100)])
    assert "abnormal_traffic_volume" in signals
    assert "abnormal_data_movement" not in signals
    assert "ddos_indication" not in signals  # cannot multiply two alleged deviations


def test_incomplete_history_bucket_does_not_become_zero_measured_volume():
    rows=history(0,0)
    rows[0]=event(0,8,byte=None,conn=0)
    signals,_=analyze([*rows,event(50,1,byte=1_000_000,conn=100)])
    assert "abnormal_traffic_volume" in signals
    assert "abnormal_data_movement" not in signals and "ddos_indication" not in signals


def test_unknown_current_field_does_not_claim_comparable_complete_bucket():
    signals,_=analyze([*history(0,None),event(50,1,byte=1_000_000),event(51,1.5,byte=None)])
    assert not {"abnormal_traffic_volume","abnormal_data_movement","ddos_indication"} & signals


def test_absolute_measured_lower_bound_preserves_explicit_dense_signal():
    edges=[("svc","known")]
    g={"edges":edges,"expected_pin":graph_pin(TENANT,edges)}
    signals,_=analyze([event(50,1,byte=60_000_000,peer="unapproved"),
                        event(51,1.5,byte=None,peer="unapproved")],g)
    assert {"unexpected_service_communication","abnormal_data_movement"} <= signals


def test_explicit_loss_and_mitigation_signals_do_not_require_volume_history():
    signals,_=analyze([event(50,1,byte=None,loss=.2,action="ddos_signal",outcome="failure")])
    assert {"packet_loss","ddos_indication"} <= signals
    assert "short_swarm_ddos_pattern" not in signals
