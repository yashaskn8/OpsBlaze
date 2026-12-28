"""Keep provider mitigation context distinct from measured degradation or swarm."""
from datetime import UTC, datetime, timedelta

from backend.security_analytics import analyze
from backend.security_correlation import correlate_incidents
from backend.security_infra_data import analyze_network_domain
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin, rank

NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
TENANT = "mitigation-lab"


def receipt(n=0, *, outcome="unknown", peer="peer", loss=None, latency=None):
    return SecurityEventV2(
        version=2, tenant=TENANT, source="mitigation", event_id=f"event-{n}",
        asset="edge", kind="network", action="ddos_signal", outcome=outcome,
        observed=NOW - timedelta(seconds=30), peer=peer,
        packets_per_second=120000, bytes_dropped=9000000,
        loss_ratio=loss, latency_ms=latency,
    )


def graph(rows):
    edges = [("edge", peer) for peer in sorted({r.peer for r in rows})]
    return {"edges": edges, "expected_pin": graph_pin(TENANT, edges)}


def infra(rows):
    result, out = analyze_network_domain(
        tenant=TENANT, investigation_id="mitigation", events=rows, until=NOW,
    )
    assert not result["effect_authorized"] and not out.effect_authorized
    return {sig for row in result["signals"] for sig in row["signals"]}, result, out


def analytics(rows):
    result = analyze(rows, TENANT, NOW)
    assert not result["promotion_eligible"]
    return set(result["reports"][0]["signals"]), result["reports"][0]


def test_counter_only_mitigation_is_context_not_failure_or_swarm():
    row = receipt()
    sig, data, out = infra([row])
    assert not sig and not out.hypotheses
    assert data["mitigation_context"] == [{
        "asset": "edge", "source": "mitigation", "category": "insufficient_evidence",
        "observation": "mitigation_indication_state_unverified", "outcome": "unknown",
        "packets_per_second": 120000, "bytes_dropped": 9000000,
        "citations": ["event:mitigation:event-0"],
    }]
    assert "mitigation_active_state_unverified" in out.confidence_limitations
    sig, report = analytics([row])
    assert not sig and report["category"] == "insufficient_evidence"
    assert not correlate_incidents([row], tenant=TENANT)["relevant_alerts"]
    assert not rank([row], tenant=TENANT, until=NOW, **graph([row]))["ranked"]


def test_measured_loss_and_latency_remain_operational_with_unknown_mitigation_state():
    row = receipt(loss=.2, latency=1500.)
    sig, _, _ = infra([row])
    assert sig == {"packet_loss", "network_degradation"}
    assert analytics([row])[0] == sig
    assert correlate_incidents([row], tenant=TENANT)["relevant_alerts"] == 1
    ranked = rank([row], tenant=TENANT, until=NOW, **graph([row]))
    assert ranked["ranked"][0]["service"] == "edge" and not ranked["effect_authorized"]


def test_explicit_active_provider_signal_is_indication_but_not_swarm():
    row = receipt(outcome="failure")
    assert infra([row])[0] == {"ddos_indication"}
    assert analytics([row])[0] == {"ddos_indication"}
    assert correlate_incidents([row], tenant=TENANT)["relevant_alerts"] == 1
    assert rank([row], tenant=TENANT, until=NOW, **graph([row]))["ranked"][0]["service"] == "edge"


def test_peer_cardinality_preserves_distinct_swarm_evidence():
    rows = [receipt(i, outcome="failure", peer=f"peer-{i}") for i in range(10)]
    expected = {"ddos_indication", "short_swarm_ddos_pattern"}
    assert infra(rows)[0] == expected
    assert analytics(rows)[0] == expected
    assert correlate_incidents(rows, tenant=TENANT)["relevant_alerts"] == 10
