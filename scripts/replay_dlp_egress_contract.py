"""Same controlled Agent15 evidence cases on original and corrected source.

No attack or live source activity. These are provenance contract controls, not
a benchmark of field exfiltration detection.
"""
from datetime import UTC, datetime
import json

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.security_ingest import SecurityEventV2
from backend.security_infra_data import DataAccessObservation, analyze_data_protection

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def make_flow():
    return SecurityEventV2(version=2, tenant="scope", source="net-sensor", event_id="flow-1",
                           asset="service", kind="network", observed=NOW,
                           action="flow", outcome="success", peer="peer-1",
                           bytes_sent=65_000_000, connections=1)


def make_access(authorized):
    return DataAccessObservation(
        event_id="access-1", tenant="scope", asset="service", dataset_id="pseudonymized-dataset",
        data_classification="restricted_pii_pci", principal_hash="pseudonymous-account",
        role_scope="service" if authorized else "read_only", action="export", rows_accessed=65_000,
        bytes_transferred=65_000_000, destination_zone="backup_vault" if authorized else "external_unapproved",
        authorized_policy_match=authorized, observed_at=NOW)


def main():
    flow = make_flow()
    scenarios = {"raw_volume_only": [], "authorized_backup_plus_unlinked_volume": [make_access(True)],
                 "confirmed_policy_violation_structured_access": [make_access(False)]}
    results = {}
    for name, records in scenarios.items():
        report, out = analyze_data_protection(tenant="scope", investigation_id="inv-dlp-replay",
                                             events=[flow], data_observations=records)
        actual = AgenticDefenseControlPlane().investigate_omega_x(
            tenant="scope", investigation_id="inv-dlp-replay", events=[flow], until=NOW,
            data_observations=records, freshness_report={"checked":True},
            budget=ExecutionBudget(max_steps=64,max_concurrency=1,deadline_seconds=120))
        if report["effect_authorized"] is not False or out.effect_authorized is not False or actual["effect_authorized"] is not False:
            raise ValueError("unexpected authority")
        results[name] = {
            "direct_findings": [{k:f[k] for k in ("category","signals","citations")} for f in report["findings"]],
            "unattributed_context": report.get("unattributed_egress_context", []),
            "role_status": out.execution_status,
            "counterevidence_count": len(out.counterevidence),
            "actual_dlp_recommendations": [
                {"target": r.get("target_asset"), "evidence_citations": r.get("evidence_citations")}
                for r in actual["recommendations"] if r["action_type"] == "data_access_policy_review"
            ],
            "ordinary_triage_counts": actual["triage"]["category_counts"],
            "independent_verdict": actual["independent_verification"]["verdict"],
            "effect_authorized": False,
        }
    print(json.dumps(results, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
