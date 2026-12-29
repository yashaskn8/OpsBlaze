"""Controlled native collaboration witness, no real data or prediction accuracy."""
from datetime import UTC, datetime
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget, sign_policy_version
from backend.data_access_evidence import DataAccessObservation
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def inputs():
    bad = DataAccessObservation(
        event_id="sensitive-bad", tenant="scope", asset="service", dataset_id="dataset-x",
        data_classification="restricted_pii_pci", principal_hash="reader-1", role_scope="read_only",
        action="export", rows_accessed=100, bytes_transferred=1000,
        destination_zone="external_unapproved", authorized_policy_match=False, observed_at=NOW,
    )
    ok = bad.model_copy(update={"event_id": "scheduled-ok", "dataset_id": "dataset-y",
        "principal_hash": "writer-2", "role_scope": "service", "destination_zone": "backup_vault",
        "authorized_policy_match": True})
    endpoint = [SecurityEventV2(
        version=2, tenant="scope", source="edr", event_id=event_id, asset="service",
        kind="endpoint", observed=NOW, action=action, outcome="unknown", severity=8,
    ) for event_id, action in (("file", "file_integrity"), ("process", "process_anomaly"))]
    return bad, ok, endpoint


def run(rows, events=(), *, disabled=(), checked=True, extended=True):
    key = Ed25519PrivateKey.generate()
    policy = sign_policy_version(policy_id="local-ablation", version=1,
        allowed_agent_roles=tuple(role for role in ALL_ANALYTICAL_AGENT_CONTRACTS if role not in disabled),
        max_delegation_depth=4, private_key=key)
    reply = AgenticDefenseControlPlane().investigate(
        tenant="scope", events=list(events), until=NOW, data_observations=list(rows),
        include_extended_agents=extended, freshness_report={"checked": True} if checked else None,
        policy=policy, policy_public_key=key.public_key(),
        budget=ExecutionBudget(max_concurrency=1, max_steps=64, deadline_seconds=60),
    )
    accounting = reply["execution_accounting"]["per_agent"]
    if (reply["effect_authorized"] is not False or reply["promotion_eligible"] is not False
            or reply["collective_review"]["independence_proven"] is not False
            or any(accounting[role]["status"] != "skipped" for role in disabled)):
        raise ValueError("unexpected authority, independence or ablation status")
    return reply


def summarize(reply):
    recovery = reply.get("recovery_outcome_verification")
    executor = reply.get("executor_component")
    if recovery and (recovery.get("effect_authorized") is not False or
                     recovery.get("action_executed") is not False or
                     recovery.get("incident_closure_eligible") is not False):
        raise ValueError("unexpected recovery authority")
    if executor and executor.get("real_world_effect_authorized") is not False:
        raise ValueError("unexpected executor authority")
    return {
        "assets": {a["asset"]: {
            "outcome": a["outcome"], "records": a["suspicious_records"], "challenges": a["unresolved_challenges"],
            "record_scoped_contexts": a.get("record_scoped_contexts"),
            "roles": a["citing_roles"], "modalities": a["modalities"],
            "source_ids": a["distinct_source_ids"], "gaps": a["gaps"],
        } for a in reply["collective_review"]["assets"]},
        "role_status": {role: reply["execution_accounting"]["per_agent"][role]["status"]
                        for role in ("data_protection", "endpoint_intelligence")
                        if role in reply["execution_accounting"]["per_agent"]},
        "triage": reply["triage"]["category_counts"],
        "disagreements": reply["evidence_graph"]["disagreement_count"],
        "recommendation_types": sorted(r["action_type"] for r in reply["recommendations"]),
        "verification": reply["independent_verification"]["verdict"],
        "rca_abstained": reply["rca"].get("abstained"),
        "recovery": ({k:v for k,v in recovery.items() if k != "outcome_provenance_sha256"} if recovery else None),
        "executor": executor,
        "effect_authorized": reply["effect_authorized"],
        "promotion_eligible": reply["promotion_eligible"],
    }


def study():
    bad, ok, endpoint = inputs()
    pairs = {
        "suspicious_only": ([bad], [], {}),
        "approved_only": ([ok], [], {}),
        "same_asset_independent_access": ([bad, ok], [], {}),
        "different_asset_independent_access": ([bad, ok.model_copy(update={"asset": "other"})], [], {}),
        "mixed_domains_full": ([bad, ok], endpoint, {}),
        "mixed_domains_shuffled": ([ok, bad], endpoint[::-1], {}),
        "mixed_domains_dlp_skipped": ([bad, ok], endpoint, {"disabled": ("data_protection",)}),
        "mixed_domains_endpoint_skipped": ([bad, ok], endpoint, {"disabled": ("endpoint_intelligence",)}),
        "mixed_domains_both_skipped": ([bad, ok], endpoint, {"disabled": ("data_protection", "endpoint_intelligence")}),
        "mixed_domains_core12": ([bad, ok], endpoint, {"extended": False}),
        "missing_freshness": ([bad, ok], endpoint, {"checked": False}),
        "real_endpoint_challenge": ([bad,ok], endpoint[:1], {}),
        "ambiguous_access_receipt": ([bad,bad.model_copy(update={"authorized_policy_match": True})], [], {}),
    }
    return {label:summarize(run(rows, events, **kwargs)) for label,(rows,events,kwargs) in pairs.items()}


if __name__ == "__main__":
    print(json.dumps(study(), sort_keys=True, indent=2, allow_nan=False))
