"""Direct infrastructure agents preserve source, timing and corroboration boundaries."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.security_infra_data import (
    analyze_endpoint_domain,
    analyze_network_domain,
    triage_alerts_independently,
)
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin

NOW = datetime(2026, 2, 7, 12, tzinfo=UTC)
TENANT = "infra-lab"
INV = "infra-receipts"
EDGE = [("svc", "peer")]
GRAPH = {"edges": EDGE, "expected_pin": graph_pin(TENANT, EDGE)}


def event(n, *, kind="network", action="flow", outcome="unknown", minutes=1, source="sensor", **fields):
    return SecurityEventV2(
        version=2, tenant=TENANT, source=source, event_id=f"e-{n}", asset="svc",
        kind=kind, action=action, outcome=outcome,
        observed=NOW - timedelta(minutes=minutes), **fields,
    )


def flow(n, *, minutes=1, byte=0, count=0, loss=0., outcome="success"):
    return event(n, minutes=minutes, outcome=outcome, peer="peer", bytes_sent=byte,
                 connections=count, loss_ratio=loss, latency_ms=10.)


def analyze(rows, graph=GRAPH):
    data, out = analyze_network_domain(
        tenant=TENANT, investigation_id=INV, until=NOW, events=rows, graph=graph
    )
    assert not data["effect_authorized"] and not out.effect_authorized
    return {sig for row in data["signals"] for sig in row["signals"]}, out


def history():
    return [flow(i, minutes=b+t*.1) for i, (b,t) in enumerate((b,t) for b in (8,13,18) for t in (0,1))]


def test_future_network_observation_cannot_support_current_hypothesis():
    current = flow(1, loss=0.)
    future = flow(2, minutes=-1, loss=.9)
    actual, out = analyze([current, future])
    assert not actual
    assert "event:sensor:e-2" not in out.input_evidence_refs


def test_exact_network_replay_is_not_independent_dns_amplification_count():
    row = event(1, kind="dns", action="nxdomain", outcome="failure", peer="peer")
    sigs, out = analyze([row] * 20, graph=None)
    assert not sigs
    assert out.input_evidence_refs == ("event:sensor:e-1",)


def test_conflicting_network_receipt_fails_closed():
    row = flow(1)
    with pytest.raises(ValueError, match="conflicting observations"):
        analyze([row, row.model_copy(update={"loss_ratio":.9})])


@pytest.mark.parametrize("outcome,when", [("failure",2),("unknown",2),("success",30),("success",.5),("success",-1)])
def test_nonqualifying_change_cannot_hide_network_shift(outcome, when):
    change = event(99, kind="kubernetes", action="deployment_change", outcome=outcome,
                   minutes=when, change_id="change-99", source="deploy")
    sigs, out = analyze([*history(), flow(50, byte=2_000_000, count=20), change])
    assert "abnormal_traffic_volume" in sigs
    assert not out.counterevidence


def test_successful_preceding_change_is_cited_context_not_authority():
    shift = flow(50, byte=2_000_000, count=20)
    change = event(99, kind="kubernetes", action="deployment_change", outcome="success",
                   minutes=2, change_id="change-99", source="deploy")
    sigs, out = analyze([*history(), shift, change])
    assert "abnormal_traffic_volume" in sigs
    item, = out.counterevidence
    assert item["detail"] == "observed_change_coincides_with_traffic_volume_shift_authorization_unverified"
    assert "event:deploy:e-99" in item["citations"] and "event:deploy:e-99" in out.input_evidence_refs
    # Pinning the actual peer graph remains necessary even for context.
    assert not analyze([*history(), shift, change], graph=None)[1].counterevidence


def test_two_same_family_endpoint_alerts_do_not_claim_multi_signal_corroboration():
    rows = [event(i, kind="endpoint", action="file_integrity", severity=9, outcome="failure") for i in range(2)]
    _, out = analyze_endpoint_domain(tenant=TENANT, investigation_id=INV, events=rows)
    finding, = out.hypotheses
    assert not finding["corroborated_multi_signal"]
    assert out.confidence < .82
    second = rows[1].model_copy(update={"action":"process_anomaly"})
    _, supported = analyze_endpoint_domain(tenant=TENANT, investigation_id=INV, events=[rows[0], second])
    assert supported.hypotheses[0]["corroborated_multi_signal"]
    assert "ransomware_ioa" in supported.hypotheses[0]["signals"]
    assert supported.confidence == .82 and not supported.effect_authorized


def test_raw_triage_cross_tenant_cannot_raise_local_asset_priority():
    row = event(0, kind="metric", action="degradation", outcome="failure").model_copy(update={"tenant":"other"})
    with pytest.raises(PermissionError):
        triage_alerts_independently(tenant=TENANT, investigation_id=INV, events=[row], domain_findings={})
