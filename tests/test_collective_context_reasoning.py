"""Contract falsification for proposal-only evidence entering collective reasoning.

These are real role outputs on bounded local typed inputs, not detector accuracy
cases. Tests must be executed against baseline and candidate before integration.
"""
from datetime import UTC, datetime, timedelta

from backend.collaborative_intelligence import (
    EvidenceGraph,
    GraphEvidenceBinding,
    correlate_cross_domain_incidents,
    investigate_root_cause,
)
from backend.security_connectors import normalize_batch
from backend.security_infra_data import analyze_data_protection, analyze_network_domain
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
TENANT = "context-reasoning-lab"
INV = "context-reasoning-lab"


def ref(row):
    return f"event:{row.source}:{row.event_id}"


def binding(row, alias=None):
    return GraphEvidenceBinding(
        alias or ref(row), ref(row), row.asset, row.kind, row.observed, row.source,
    )


def graph(rows, extra=()):
    g = EvidenceGraph(tenant=TENANT, investigation_id=INV)
    g.bind_primary_evidence([binding(row) for row in rows] + list(extra))
    return g


def network(rows):
    return analyze_network_domain(tenant=TENANT, investigation_id=INV, events=rows, until=NOW)


def root_cause(rows, g):
    result, out = investigate_root_cause(
        tenant=TENANT, investigation_id=INV, events=rows,
        until=NOW, graph=None, evidence_graph=g,
    )
    assert result["abstained"] and out.execution_status == "abstained"
    assert not result["effect_authorized"] and not out.effect_authorized
    return result


def correlation(rows, g):
    result, out = correlate_cross_domain_incidents(
        tenant=TENANT, investigation_id=INV, events=rows,
        until=NOW, graph=None, evidence_graph=g,
    )
    assert not result["effect_authorized"] and not out.effect_authorized
    return result


def event(i, *, kind="network", action="flow", outcome="success", **kwargs):
    return SecurityEventV2(
        version=2, tenant=TENANT, source="collector", event_id=f"reading-{i}",
        asset="checkout", kind=kind, action=action, outcome=outcome,
        observed=NOW - timedelta(seconds=30), **kwargs,
    )


def test_unknown_mitigation_context_does_not_manufacture_a_root_cause_candidate():
    rows = normalize_batch(
        "ddos_mitigation",
        [{"timestamp": (NOW-timedelta(seconds=30)).isoformat(),
          "target_service":"checkout","packets_per_sec":120000,"bytes_dropped":9000000}],
        tenant=TENANT,source="mitigation",salt=b"context-lab-salt-only",
    )
    data,out = network(rows)
    assert not data["signals"] and not out.hypotheses
    assert data["mitigation_context"][0]["outcome"] == "unknown"
    g = graph(rows)
    g.ingest_agent_output(out)
    result = root_cause(rows,g)
    assert result["state"] == "no_pinned_graph" and not result["ranked"]
    assert correlation(rows,g)["incident_count"] == 0


def test_unlinked_large_network_volume_does_not_become_data_domain_corroboration():
    rows = [event(1, outcome="failure", peer="db",bytes_sent=60_000_000,loss_ratio=.2)]
    net, net_out = network(rows)
    dlp, data_out = analyze_data_protection(tenant=TENANT,investigation_id=INV,events=rows)
    assert "packet_loss" in net["signals"][0]["signals"]
    assert not dlp["findings"] and dlp["unattributed_egress_context"]
    g = graph(rows)
    g.ingest_agent_output(net_out)
    g.ingest_agent_output(data_out)
    result = correlation(rows,g)
    incident, = result["incidents"]
    assert incident["corroborating_domains"] == ["network_intelligence"]
    assert ref(rows[0]) in {
        f"event:{cite[0]}:{cite[1]}" if isinstance(cite,(list,tuple)) else cite
        for cite in incident["evidence_citations"]
    }
    lead, = root_cause(rows,g)["ranked"]
    assert lead["service"] == "checkout"
    assert lead["observed"] == ["network"] and lead["support"] == 1
    assert lead["citing_agents"] == ["network_intelligence"]


def test_sealed_empty_roster_cannot_be_bypassed_by_raw_input_fallback():
    row = event(2,kind="metric",action="degradation",outcome="failure")
    g = graph([])
    g.add_node(node_id="metric-finding",kind="agent_finding",
               source_agent="alert_triage",asset=row.asset,category="operational_failure",
               data={"citations":[ref(row)]})
    assert not root_cause([row],g)["ranked"]
    # Real direct caller with an explicitly unsealed graph still has the current
    # raw-input scope contract. It cannot manufacture further modalities.
    unsealed = EvidenceGraph(tenant=TENANT,investigation_id=INV)
    unsealed.add_node(node_id="metric-finding",kind="agent_finding",
                      source_agent="alert_triage",asset=row.asset,category="operational_failure",
                      data={"citations":[ref(row)]})
    row_out, = root_cause([row],unsealed)["ranked"]
    assert row_out["support"] == 1 and row_out["citations"] == [ref(row)]


def test_category_scoped_triage_alias_is_counted_once_not_unrelated_context_modality():
    metric = event(3,kind="metric",action="degradation",outcome="failure")
    clean = event(4,peer="db",bytes_sent=10,loss_ratio=0.)
    g = graph([metric,clean],extra=[binding(metric,"alias:metric")])
    g.add_node(node_id="triage",kind="agent_finding",source_agent="alert_triage",
               asset="checkout",category="operational_failure",
               data={
                   "citations":[ref(metric),ref(clean)],
                   "citations_by_category":{"operational_failure":["alias:metric",ref(metric)]},
               })
    lead, = root_cause([metric,clean],g)["ranked"]
    assert lead["support"] == 1 and lead["observed"] == ["metric"]
    assert lead["citations"] == [ref(metric)]


def test_matching_reference_with_disputed_modality_cannot_support_current_raw_event():
    row = event(5,kind="metric",action="degradation",outcome="failure")
    g = EvidenceGraph(tenant=TENANT,investigation_id=INV)
    # Corrupt metadata for the same apparent receipt. Raw metric cannot be
    # converted into a differently declared source/modality by graph aliasing.
    g.bind_primary_evidence([
        GraphEvidenceBinding(ref(row),ref(row),row.asset,"network",row.observed,row.source),
    ])
    g.add_node(node_id="graph-dispute",kind="agent_finding",source_agent="network_intelligence",
               asset=row.asset,category="operational_failure",data={"citations":[ref(row)]})
    assert not root_cause([row],g)["ranked"]
