"""Emit observed collective wiring and bounded degradation on existing bank fixtures.

Not a held accuracy study: selects named pre-existing positive, operational,
mixed and impaired cases for engineering path verification only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from backend.agentic_defense import AgenticDefenseControlPlane
from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)

TENANT = "bank-sandbox-tenant"
CUTOFF = datetime(2026, 12, 26, 12, tzinfo=UTC)
CASES = (
    "bank-07-endpoint-ransomware-ioa",
    "bank-09-monitoring-disruption",
    "bank-11-operational-dependency-outage",
    "bank-14-mixed-operational-and-security",
)
PREFIX = "TITAN_OMEGA_XV_"


def run_one(fixture, *, extended: bool, fail_role: str | None = None):
    result = AgenticDefenseControlPlane().investigate(
        tenant=TENANT,
        events=fixture.events,
        until=CUTOFF,
        graph=banking_pinned_graph(TENANT),
        freshness_report=fixture.freshness_report,
        api_observations=fixture.api_observations,
        financial_transactions=fixture.financial_transactions,
        data_observations=fixture.data_observations,
        cloud_configs=fixture.cloud_configs,
        service_accounts=fixture.service_accounts,
        asset_criticality=BANKING_ASSET_CRITICALITY,
        include_extended_agents=extended,
        fault_inject_agent=fail_role,
    )
    review = result["collective_review"]
    graph = result["evidence_graph"]
    outputs = result["agent_outputs"]
    records = result["execution_accounting"]["per_agent"]
    return {
        "case_id": fixture.scenario_id,
        "profile": result["investigation_profile"],
        "injected_local_failure": fail_role,
        "actual_invocations": result["agents_invoked"],
        "stage_checkpoints": [
            s["stage"] for s in result["concurrency_telemetry"]["stage_checkpoints"]
        ],
        "elapsed_ms": result["concurrency_telemetry"]["total_investigation_ms"],
        "roles": {
            role: {
                "status": state["status"],
                "tool_calls": state["tool_calls"],
                "duration_ms": state["duration_ms"],
                "observation_count": len(outputs.get(role, {}).get("observations", ())),
                "declared_reference_count": len(
                    outputs.get(role, {}).get("input_evidence_refs", ())
                ),
                "missing_information_count": len(
                    outputs.get(role, {}).get("missing_information", ())
                ),
            }
            for role, state in sorted(records.items())
        },
        "triage": result["triage"]["category_counts"],
        "disagreement_types": dict(
            Counter(x["disagreement_type"] for x in graph["disagreements"])
        ),
        "visible_edge_relations": dict(Counter(e["relation"] for e in graph["edges"])),
        "full_graph_counts": {
            "nodes": graph["node_count"],
            "edges": graph["edge_count"],
            "node_projection_complete": graph["node_projection_complete"],
            "edge_projection_complete": graph["edge_projection_complete"],
        },
        "active_review": {
            "method": review["method"],
            "status": review["status"],
            "nodes_examined": review["nodes_examined"],
            "references_examined": review["references_examined"],
            "unavailable_roles": review["unavailable_roles"],
            "freshness_status": review["freshness_status"],
            "outcome_counts": dict(Counter(a["outcome"] for a in review["assets"])),
            "suspicious_record_asset_pairs": sum(
                a["suspicious_records"] for a in review["assets"]
            ),
            "operational_record_asset_pairs": sum(
                a["operational_records"] for a in review["assets"]
            ),
            "gap_counts": dict(
                sum((Counter(a["gaps"]) for a in review["assets"]), Counter())
            ),
            "corroborating_roles": sorted(
                {role for a in review["assets"] for role in a["citing_roles"]}
            ),
            "source_identity_counts_by_asset": [
                len(a["distinct_source_ids"]) for a in review["assets"]
            ],
            "independence_proven": review["independence_proven"],
        },
        "authenticated_audit_handoffs": [
            (h["sender_agent"], h["recipient_agent"])
            for h in result["authenticated_handoffs"]
        ],
        "verification_verdict": result["independent_verification"]["verdict"],
        "verification_warnings": result["independent_verification"].get("warnings", []),
        "recommendation_count": len(result["recommendations"]),
        "abstention": result["abstention"],
        "effect_authorized": result["effect_authorized"],
        "promotion_eligible": result["promotion_eligible"],
    }


def main(output: Path) -> None:
    fixtures = {
        f.scenario_id: f
        for f in build_banking_qualification_fixtures(tenant=TENANT, until=CUTOFF)
    }
    cases = [
        run_one(fixtures[case], extended=extended)
        for case in CASES
        for extended in (False, True)
    ]
    failure = run_one(
        fixtures[CASES[0]], extended=True, fail_role="endpoint_intelligence"
    )
    nominal = next(
        c
        for c in cases
        if c["case_id"] == CASES[0] and c["profile"]["name"] == "extended_19"
    )
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    context = {
        "source_commit": source,
        "scope": "owned, previously exposed bank path controls; not held intelligence efficacy",
        "command": "python -m scripts.qualify_omega_xv_collaboration_paths <new_output_directory>",
        "fixture_definition_sha256": hashlib.sha256(
            Path("backend/evaluation/banking_reference_env.py").read_bytes()
        ).hexdigest(),
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    # Observed dispatch is separate from static read dependencies.
    matrix = []
    for role, contract in ALL_ANALYTICAL_AGENT_CONTRACTS.items():
        measured = [c["roles"][role] for c in cases if role in c["roles"]]
        matrix.append(
            {
                "role": role,
                "agent_number": contract.agent_number,
                "registered_surface": sorted(contract.allowed_tools),
                "eligible_cases": len(measured),
                "status_counts": dict(Counter(r["status"] for r in measured)),
                "observations": sum(r["observation_count"] for r in measured),
                "declared_refs": sum(r["declared_reference_count"] for r in measured),
                "assets_with_resolved_category_evidence_cases": sum(
                    role in c["active_review"]["corroborating_roles"] for c in cases
                ),
                "effect_authority": False,
            }
        )
    paths = [
        {
            "entry": "POST /v1/security/investigate",
            "profile": "core_12",
            "source": "backend/routers/security.py:run_agentic_investigation",
            "limitation": "no explicit freshness_report input",
        },
        {
            "entry": "POST /v1/security/omega-x/investigate",
            "profile": "extended_19",
            "source": "backend/routers/security.py:run_omega_x_investigation",
            "limitation": "limited request auxiliary record types",
        },
        {
            "entry": "POST /v1/security/investigations/durable",
            "profile": "core_12",
            "source": "backend/routers/security.py:run_durable_agentic_investigation_route",
            "limitation": "default durable route cannot select extended evidence schema",
        },
        {
            "entry": "AgenticDefenseWorkflow -> execute_durable_agentic_investigation",
            "profile": "core_12 default, extended when requested",
            "source": "backend/workflows/agentic_defense.py; backend/workflows/agentic_activities.py",
            "limitation": "activity passes events/graph/freshness/notes, not every extended auxiliary stream",
        },
        {
            "entry": "AgenticDefenseControlPlane.investigate_stream_windows",
            "profile": "extended_19 default, core_12 selectable",
            "source": "backend/agentic_defense.py",
            "limitation": "global admission but separate window investigations, no cross-window fusion",
        },
        {
            "entry": "Agent20/Component19 simulator path",
            "profile": "outcome verification only when extended",
            "source": "backend/controlled_response.py:verify_recovery_and_outcomes",
            "limitation": "isolated executor is not a graph analytical participant; no action without receipt/sandbox",
        },
    ]
    deps = [
        [
            "telemetry_integrity",
            "downstream domain readers",
            "admission/freshness properties",
        ],
        [
            "identity_intelligence",
            "financial_transaction_intelligence",
            "identity_risk_since; no new provider access",
        ],
        [
            "network/identity/endpoint/application/cloud/data/financial",
            "alert_triage",
            "actual domain findings",
        ],
        [
            "domain graph",
            "incident_correlation",
            "resolved recent category-bound observations; not independence",
        ],
        [
            "domain graph",
            "rca_investigation",
            "disagreements/alternative missing-topology review; same underlying observations",
        ],
        [
            "triage/exposure/RCA",
            "business_impact_intelligence",
            "affected assets and dependencies",
        ],
        [
            "domain/triage/exposure/business impact",
            "response_recommendation",
            "read-only finding/ranking inputs",
        ],
        [
            "graph and earlier output",
            "adversarial_verification",
            "challenge only; no extra primary observation",
        ],
        [
            "bounded shared graph review and actual freshness",
            "independent_verification",
            "same-input gaps, scoped evidence, warnings",
        ],
        [
            "simulator receipt and sandbox",
            "recovery_outcome_verification",
            "actual outcome observations; not agent consensus",
        ],
    ]
    all_refs = {
        "COLLABORATION_MATRIX": {
            **context,
            "matrix": matrix,
            "executor": "separate, not counted",
            "cases": cases,
        },
        "DEPENDENCY_GRAPH": {
            **context,
            "profiles": paths,
            "static_read_dependencies": deps,
            "observed_stage_paths": [
                {
                    "case": c["case_id"],
                    "profile": c["profile"]["name"],
                    "stages": c["stage_checkpoints"],
                    "audit_handoffs": c["authenticated_audit_handoffs"],
                }
                for c in cases
            ],
            "limits": [
                "signed triage-to-RCA receipt is made after RCA executes; not a consumed request",
                "threat/predictive outputs alone do not establish independent downstream contribution",
            ],
        },
        "DISAGREEMENT_QUALIFICATION": {
            **context,
            "case_results": [c for c in cases if c["case_id"] in CASES[1:]],
            "controlled_pre_fix_bank11": {
                "source": "c0c92ce62db8d0e37ec8a67ec1d76fa97abae6a9",
                "recomputed_triage_operational": 3,
                "recomputed_graph_security_disagreements": 2,
                "ledger_suspicious_records": 2,
                "ledger_operational_records": 2,
                "ledger_review_outcome": "contradicted",
                "replication": "Run this existing bank11 extended with exact fixture inputs on c0c92ce; inspect graph hypotheses and collective_review.",
            },
            "limit": "bank11 was already a known operational fixture; defect correction not population accuracy.",
        },
        "GRACEFUL_DEGRADATION": {
            **context,
            "nominal_endpoint_case": nominal,
            "same_endpoint_case_with_owned_failure_hook": failure,
            "monitoring_impairment_cases": [
                c for c in cases if c["case_id"] == CASES[1]
            ],
            "remaining_limitation": "another permitted role continuing is not evidence it recovered the missing modality; no synthesized agent verdicts.",
        },
    }
    output.mkdir(exist_ok=False)
    for key, report in all_refs.items():
        name = (
            "AGENT_" + key
            if key in ("COLLABORATION_MATRIX", "DEPENDENCY_GRAPH")
            else key
        )
        with (output / f"{PREFIX}{name}.json").open("x") as f:
            json.dump(report, f, allow_nan=False, indent=2, sort_keys=True)
            f.write("\n")
    print(f"Executed {len(cases) + 1} pre-existing fixture paths; all non-authorizing.")
    for row in cases + [failure]:
        print(
            row["case_id"],
            row["profile"]["name"],
            row["injected_local_failure"],
            row["active_review"]["outcome_counts"],
            row["verification_verdict"],
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("new_output_directory", type=Path)
    main(p.parse_args().new_output_directory)
