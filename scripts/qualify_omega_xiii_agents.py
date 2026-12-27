"""Measure actual agent execution and paired, fixed-input ablations on existing fixtures.

From repository root: python -m scripts.qualify_omega_xiii_agents
No internet, DB, production system or side effects outside the report directory required.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.agent_ablation_audit import run_independent_verification_stress_suite
from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from backend.agentic_defense import (
    AgenticDefenseControlPlane,
    ExecutionBudget,
    sign_policy_version,
)
from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)

FIXED_TIME = datetime(2026, 12, 26, 12, tzinfo=UTC)
TENANT = "bank-sandbox-tenant"
ROLES = tuple(ALL_ANALYTICAL_AGENT_CONTRACTS)
GROUPS = {
    "joint_domain": {
        "identity_intelligence",
        "application_api_security",
        "financial_transaction_intelligence",
    },
    "joint_review": {"adversarial_verification", "independent_verification"},
    "joint_synthesis": {
        "incident_correlation",
        "rca_investigation",
        "business_impact_intelligence",
    },
}


def run(out_dir: Path, *, timing: bool = True) -> None:
    fixtures = build_banking_qualification_fixtures(tenant=TENANT, until=FIXED_TIME)
    ids = [f.scenario_id for f in fixtures]
    assert len(set(ids)) == len(ids) == 14
    graph = banking_pinned_graph(TENANT)
    roster = defaultdict(
        lambda: {
            "status": Counter(),
            "calls": Counter(),
            "observations": 0,
            "input_refs": 0,
            "counterevidence": 0,
            "hypotheses": 0,
            "missing": 0,
            "latencies_ms": [],
        }
    )
    labels = {f.scenario_id: bool(f.expected_suspicious_detected) for f in fixtures}
    inputs = {
        f.scenario_id: dict(
            tenant=TENANT,
            until=FIXED_TIME,
            graph=graph,
            events=f.events,
            api_observations=f.api_observations,
            data_observations=f.data_observations,
            financial_transactions=f.financial_transactions,
            cloud_configs=f.cloud_configs,
            service_accounts=f.service_accounts,
            freshness_report=f.freshness_report,
            asset_criticality=BANKING_ASSET_CRITICALITY,
        )
        for f in fixtures
    }
    base = {}
    rows = []
    k = Ed25519PrivateKey.generate()
    configurations = [
        ("full", set()),
        *((f"without_{r}", {r}) for r in ROLES),
        *GROUPS.items(),
    ]
    for name, disabled in configurations:
        policy = sign_policy_version(
            policy_id="qualification-local",
            version=1,
            allowed_agent_roles=tuple(r for r in ROLES if r not in disabled),
            max_delegation_depth=4,
            private_key=k,
        )
        start = time.perf_counter()
        outcomes = {}
        for case_id in ids:
            res = AgenticDefenseControlPlane().investigate_omega_x(
                **inputs[case_id],
                investigation_id=f"inv-{case_id}",
                policy=policy,
                policy_public_key=k.public_key(),
                budget=ExecutionBudget(max_concurrency=2, max_steps=64),
            )
            acc = res["execution_accounting"]["per_agent"]
            assert all(
                acc[r]["status"] == "skipped" and not acc[r]["tool_calls"]
                for r in disabled
            )
            assert (
                res["effect_authorized"] is False and res["promotion_eligible"] is False
            )
            if not disabled:
                for r, record in acc.items():
                    x = roster[r]
                    x["status"][record["status"]] += 1
                    x["calls"].update(record["tool_calls"])
                    x["latencies_ms"].append(record["duration_ms"])
                    o = res["agent_outputs"].get(r)
                    if o is not None:
                        assert (
                            o["tenant"] == TENANT
                            and o["investigation_id"] == f"inv-{case_id}"
                        )
                        assert (
                            o["agent_id"] == r
                            and o["effect_authorized"] is False
                            and o["audit_id"] in record["audit_ids"]
                        )
                        for dest, src in (
                            ("observations", "observations"),
                            ("input_refs", "input_evidence_refs"),
                            ("counterevidence", "counterevidence"),
                            ("hypotheses", "hypotheses"),
                            ("missing", "missing_information"),
                        ):
                            x[dest] += len(o[src])
            v = res["independent_verification"]
            triage_available = acc["alert_triage"]["status"] == "completed"
            counts = res["triage"].get("category_counts", {})
            suspicious = (
                (int(counts.get("suspicious_observation", 0)) > 0)
                if triage_available
                else None
            )
            outcomes[case_id] = {
                "suspicious": suspicious,
                "expected_suspicious": labels[case_id],
                "recommendations": sorted(
                    {
                        (r["target_asset"], r["action_type"])
                        for r in res["recommendations"]
                    }
                ),
                "verified": v.get("verdict"),
                "citations_verified": v.get("verified_citation_count", 0),
                "citations_checked": v.get("total_citation_count", 0),
                "graph_nodes": res["evidence_graph"]["node_count"],
                "disagreements": res["evidence_graph"]["disagreement_count"],
                "business_impact_assessments": len(
                    res["business_impact_intelligence"].get("assessments", [])
                ),
                "rca_state": res["rca"].get("state"),
                "abstained": res["abstention"]["abstained"],
            }
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        if not disabled:
            base = outcomes
        scores = Counter()
        affected = {
            metric: []
            for metric in next(iter(outcomes.values()))
            if metric != "expected_suspicious"
        }
        for cid, result in outcomes.items():
            expected = labels[cid]
            pred = result["suspicious"]
            scores[
                "abstained"
                if pred is None
                else (
                    "tp"
                    if expected and pred
                    else "tn"
                    if not expected and not pred
                    else "fn"
                    if expected
                    else "fp"
                )
            ] += 1
            for metric in affected:
                if base[cid][metric] != result[metric]:
                    affected[metric].append(cid)
        scores = {s: scores[s] for s in ("tp", "fp", "tn", "fn", "abstained")}
        row = {
            "configuration": name,
            "disabled": sorted(disabled),
            "fixed_case_count": len(ids),
            "decided": len(ids) - scores["abstained"],
            "confusion": scores,
            "changes_vs_full": affected,
            "wrong_case_ids": [
                cid
                for cid, r in outcomes.items()
                if r["suspicious"] is not None and r["suspicious"] != labels[cid]
            ],
        }
        if timing:
            row["wall_ms"] = elapsed
        rows.append(row)
    reports = out_dir
    reports.mkdir(parents=True, exist_ok=True)

    def write(key, data):
        (reports / f"TITAN_OMEGA_XIII_{key}.json").write_text(
            json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
        )

    common = {
        "companion_evidence_files": [
            "TITAN_OMEGA_XIII_AGENT_COMPARISONS.json",
            "TITAN_OMEGA_XIII_EXPANDED_RECOMMENDATION_QUALIFICATION.json",
            "TITAN_OMEGA_XIII_AGENT_RESOURCE_RECOVERY.json",
        ],
        "scope": "EXPOSED, fixed synthetic fixtures from existing banking_reference_env; no raw enterprise telemetry or hidden holdout.",
        "command": "python -m scripts.qualify_omega_xiii_agents",
        "case_ids": ids,
        "fixture_source_sha256": hashlib.sha256(
            Path("backend/evaluation/banking_reference_env.py").read_bytes()
        ).hexdigest(),
        "evaluated_checkout_base": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
        "external_production_acceptance": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    # Do not benchmark invented failure-specific scenarios: replay the first
    # pre-existing fixture with each isolated runtime role unavailable in turn.
    faults = {}
    first_case = ids[0]
    for r in ROLES:
        result = AgenticDefenseControlPlane().investigate_omega_x(
            **inputs[first_case],
            investigation_id="inv-qualification-failure",
            fault_inject_agent=r,
            budget=ExecutionBudget(max_concurrency=2, max_steps=64),
        )
        outcomes_by_role = result["execution_accounting"]["per_agent"]
        faults[r] = {
            "case_id": first_case,
            "status": outcomes_by_role[r]["status"],
            "outputs_published_for_failed_role": r in result["agent_outputs"],
            "nonfailed_roles_with_output": len(set(result["agent_outputs"]) - {r}),
            "roles_marked_failed": [
                role
                for role, rec in outcomes_by_role.items()
                if rec["status"] == "failed"
            ],
            "sender_named_in_handoff": any(
                h["sender_agent"] == r for h in result["authenticated_handoffs"]
            ),
            "independent_verdict": result["independent_verification"].get("verdict"),
            "effect_authorized": result["effect_authorized"],
            "promotion_eligible": result["promotion_eligible"],
        }
    agents = []
    for r in ROLES:
        x = roster[r]
        latency = x.pop("latencies_ms")
        c = ALL_ANALYTICAL_AGENT_CONTRACTS[r]
        row = {
            "number": c.agent_number,
            "name": c.name,
            "id": r,
            "service_identity": c.service_identity,
            "allowed_tools": sorted(c.allowed_tools),
            "can_mutate": c.can_mutate,
            **x,
            "approved_for_production": False,
            "qualification": "PARTIAL",
            "isolated_unavailability_observation": faults[r],
            "coverage_limitations": "No per-role external population, hard preemption, workload identity/network, durable restart, multi-host isolation or calibrated posterior benchmark.",
        }
        if timing:
            row["median_observed_wall_ms"] = statistics.median(latency)
        agents.append(row)
    agents.append(
        {
            "number": 19,
            "id": "controlled_response_executor",
            "qualification": "PARTIAL",
            "analytical_invocations": 0,
            "isolated_lifecycle_test": "tests/test_titan_omega_x_architecture.py::test_component_19_and_agent_20_full_lifecycle_and_all_12_failure_modes",
            "limitations": "Separate existing simulator-only test; not exercised by analytical investigation or independently qualified for external effects.",
        }
    )
    write(
        "AGENT_QUALIFICATION",
        {**common, "responsibilities": sorted(agents, key=lambda x: x["number"])},
    )
    write(
        "AGENT_ABLATION",
        {
            **common,
            "metric": "Actual triage suspicious_observation vs existing fixture annotation; missing/ablated triage counted as abstained, never correct.",
            "method": "23 fixed policies on identical 14 inputs. Only allowed_role set varies: no source is removed and no label enters prediction.",
            "interpretation": "A changed recommendation or verdict is not necessarily an improvement; zero change is not proof of uselessness. No independent calibration or generalization. Graph change is structure, not correctness.",
            "configurations": rows,
            "negative_transfer": "See per-case changed signals and wrong_case_ids; no external data to determine whether changed recommendations helped operators.",
        },
    )
    stress = run_independent_verification_stress_suite()
    write(
        "COLLABORATION_QUALIFICATION",
        {
            **common,
            "full_case_outcomes": base,
            "independent_verifier_regression": stress,
            "fixed_configurations": len(configurations),
            "isolated_failure_runs": len(faults),
            "limitations": [
                "The verifier checks recommendation citations, not every claim in every output. Citation counts are not independent sources.",
                "A trusted in-process local policy/signing identity is not a network workload identity.",
                "Bounded concurrency and rejection of late outputs do not hard-interrupt arbitrary in-process handlers.",
                "Warm runtime timing is descriptive; no confidence or localization uplift can be inferred from these 14 fixtures.",
            ],
            "research": [
                {
                    "source": "https://genai.owasp.org/agentic-applications-2026/asi07-insecure-inter-agent-communication/",
                    "method": "Validate role, investigation, tenant, terminal status and invocation audit ID before publishing results; policies disable actual roles in the ablation.",
                    "assumptions": "Trusted dispatcher and source validation; no outside trust anchor introduced.",
                    "cost": "Constant per output plus linear tenant preflight.",
                    "licensing": "Conceptual security guidance, no third-party implementation or text copied.",
                },
                {
                    "source": "https://www.w3.org/TR/prov-dm/",
                    "method": "Scope evidence graphs to the investigation bundle; exclude nonexistent senders from handoff provenance.",
                    "assumptions": "Identifiers issued by trusted local orchestrator.",
                    "cost": "Constant graph ownership check before ingestion.",
                    "licensing": "Conceptual provenance model only, no implementation or text copied.",
                },
            ],
        },
    )
    print(
        json.dumps(
            {
                "agents": len(agents),
                "configs": len(rows),
                "paired_cases": len(ids),
                "runs": len(rows) * len(ids),
                "full_confusion": rows[0]["confusion"],
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=Path("docs/engineering"))
    run(parser.parse_args().out_dir)
