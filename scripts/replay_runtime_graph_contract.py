"""Read-only baseline/candidate provenance contract replay.

Run this same script against either source checkout via PYTHONPATH.
The controlled records are not incidents and are never used for field metrics.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend import collaborative_intelligence as ci

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def output(role: str, refs: tuple[str, ...], asset: str = "owned-asset") -> AgentOutput:
    return AgentOutput(
        tenant="scope", investigation_id="inv-provenance-replay", agent_id=role,
        audit_id="audit-provenance", input_evidence_refs=refs, observations=(
            {"asset": asset, "category": "suspicious_observation", "citations": list(refs)},
        ), confidence=0.8, duration_ms=0.0, execution_status="completed",
        recommended_next_step="Review input records",
    )


def main() -> None:
    actual = ci.EvidenceGraph(tenant="scope", investigation_id="inv-provenance-replay")
    new = hasattr(ci, "GraphEvidenceBinding")
    if new:
        actual.bind_primary_evidence([
            ci.GraphEvidenceBinding("event:source:actual", "record-real", "different-asset", "identity", NOW),
        ])
    invented = ("event:source:made-up-one", "event:source:made-up-two")
    actual.ingest_agent_output(output("identity_intelligence", invented))
    actual.ingest_agent_output(output("network_intelligence", invented))
    resolved = actual.determine_asset_outcome("owned-asset", independent_human_confirmation=True)
    correlation, _ = ci.correlate_cross_domain_incidents(
        tenant="scope", investigation_id="inv-provenance-replay", events=[], graph=None,
        evidence_graph=actual, until=NOW,
    )

    verifier_kwargs = {}
    if new:
        verifier_kwargs["authoritative_bindings"] = actual.primary_bindings()
    reference = "event:source:actual"
    verification, _ = ci.run_independent_verification(
        tenant="scope", investigation_id="inv-provenance-replay",
        authoritative_evidence_refs={reference},
        agent_outputs={"identity_intelligence": output("identity_intelligence", (reference,))},
        recommendations=[{"recommendation_id": "rec-provenance", "target_asset": "owned-asset",
                          "action_type": "identity_session_review_and_revocation",
                          "evidence_citations": [reference], "requires_independent_approval": True,
                          "effect_authorized": False}],
        handoffs=[], handoff_verify_key=b"", replay_guard=HandoffReplayGuard(),
        adversarial_report={}, audit_chain_valid=True, **verifier_kwargs,
    )
    result = {
        "schema": "opsblaze-graph-provenance-control-v1",
        "primary_roster_supported": new,
        "invented_citation_nodes": sum(ref in actual.nodes for ref in invented),
        "claimed_unique_records": resolved["unique_independent_evidence_count"],
        "outcome_with_unauthenticated_boolean": resolved["outcome"],
        "graph_only_incident_groups": correlation["incident_count"],
        "wrong_owner_recommendation_rejected": verification["investigation_rejected"],
        "effect_authorized": verification["effect_authorized"],
        "population": "authored defensive provenance controls; no field efficacy",
    }
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
