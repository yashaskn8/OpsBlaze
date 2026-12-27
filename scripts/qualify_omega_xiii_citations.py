"""Paired subject-binding regression, using untouched existing banking fixtures.

The input agent records are genuine outputs of the local control-plane entry point.
A second offline verifier call isolates the citation decision while holding everything
except the explicitly wrong control subject fixed. No external calls or effect adapters.
"""

from __future__ import annotations

import argparse
import inspect
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.collaborative_intelligence import run_independent_verification
from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)


def measure() -> dict:
    counts = Counter()
    cases = []
    until = datetime(2026, 12, 26, 12, tzinfo=UTC)
    tenant = "bank-sandbox-tenant"
    fixtures = build_banking_qualification_fixtures(tenant=tenant, until=until)
    outside = "unobserved-asset-control"
    for fx in fixtures:
        inv = "inv-" + fx.scenario_id
        res = AgenticDefenseControlPlane().investigate_omega_x(
            tenant=tenant,
            investigation_id=inv,
            until=until,
            events=fx.events,
            graph=banking_pinned_graph(tenant),
            api_observations=fx.api_observations,
            data_observations=fx.data_observations,
            financial_transactions=fx.financial_transactions,
            cloud_configs=fx.cloud_configs,
            service_accounts=fx.service_accounts,
            freshness_report=fx.freshness_report,
            asset_criticality=BANKING_ASSET_CRITICALITY,
            budget=ExecutionBudget(max_concurrency=2, max_steps=64),
        )
        outputs = {
            k: AgentOutput.model_validate(v) for k, v in res["agent_outputs"].items()
        }
        refs = set(outputs["independent_verification"].input_evidence_refs)
        # The verifier bounds displayed refs. This small paired probe cannot
        # use a silently truncated set as a stand-in for the complete inputs.
        assert len(refs) < 100
        extra_verifier_inputs = {}
        if "authoritative_exposure_sources" in inspect.signature(run_independent_verification).parameters:
            # Source records come from the fixed fixture, not from the agent's
            # description of a finding. Prior checkouts lack this parameter.
            from backend.supply_chain_intel import exposure_source_ref

            source_records = {exposure_source_ref(row): row for row in (*fx.cloud_configs, *fx.service_accounts)}
            assert source_records.keys() <= refs
            extra_verifier_inputs["authoritative_exposure_sources"] = source_records
        assert all(
            o.get("asset") != outside for x in outputs.values() for o in x.observations
        )
        for rec in res["recommendations"]:
            if rec["action_type"] == "monitoring_continuity_restoration":
                continue  # targets may be source lists, not individual assets
            for kind, target in (
                ("authored", rec["target_asset"]),
                ("wrong_subject", outside),
            ):
                v, _ = run_independent_verification(
                    tenant=tenant,
                    investigation_id=inv,
                    authoritative_evidence_refs=refs,
                    agent_outputs=outputs,
                    recommendations=[{**rec, "target_asset": target}],
                    handoffs=[],
                    replay_guard=HandoffReplayGuard(),
                    handoff_verify_key=b"",
                    adversarial_report={},
                    audit_chain_valid=True,
                    **extra_verifier_inputs,
                )
                accepted = not v["investigation_rejected"]
                key = (
                    ("tp" if accepted else "fn")
                    if kind == "authored"
                    else ("fp" if accepted else "tn")
                )
                counts[key] += 1
                cases.append(
                    {
                        "case": fx.scenario_id,
                        "recommendation_id": rec["recommendation_id"],
                        "action": rec["action_type"],
                        "variant": kind,
                        "verdict": v["verdict"],
                        "outcome": key,
                    }
                )
    confusion = {k: counts[k] for k in ("tp", "fp", "tn", "fn")}
    return {
        "scope": "EXPOSED synthetic subject-consistency probe. Positive = original asset on a pipeline recommendation; negative = known absent subject. Not enterprise detection, independent labels, recall of attacks, or production acceptance.",
        "command": "python -m scripts.qualify_omega_xiii_citations --out <file>",
        "assumptions": "Positive checks pipeline consistency, not whether an operator should carry out the recommendation. Transport/authentication is not evaluated by the isolated second verifier call.",
        "case_count": len(fixtures),
        "recommendation_pairs": len(cases) // 2,
        "confusion": confusion,
        "precision": counts["tp"] / max(1, counts["tp"] + counts["fp"]),
        "recall": counts["tp"] / max(1, counts["tp"] + counts["fn"]),
        "cases": cases,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    path = p.parse_args().out
    result = measure()
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(result["confusion"])
