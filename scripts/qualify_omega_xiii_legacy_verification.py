"""Unchanged historical inputs through the genuine analytical runtime. No network or effects.

Cohort is the entire legacy 120-case suite, selected before executing this reviewer.
Report distinct fixture families and repeated fixtures; never imply 120 independent incidents.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

from backend.agentic_contracts import AgentOutput, HandoffReplayGuard
from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.collaborative_intelligence import run_independent_verification
from scripts.run_titan_security_qualification import _build_120_case_suite

# Prespecified interpretation of existing scenario descriptions, not served as inference input.
# Only positive assertions with direct fixture support; other authored actions remain unadjudicated.
FAMILY_ACTIONS = {
    "healthy_control": (),
    "operational_failure_only": ("controlled_service_restoration_review",),
    "short_swarm_ddos_and_dns_amp": ("network_mitigation_review",),
    "credential_compromise_privilege_abuse": (
        "identity_session_review_and_revocation",
    ),
    "ai_assisted_east_west_lateral_movement": ("network_mitigation_review",),
    "ransomware_behavioral_ioa": (
        "endpoint_isolation_review",
        "backup_protection_verification",
    ),
    "abnormal_data_exfiltration": ("network_mitigation_review",),
    "monitoring_impairment_and_unknown": ("monitoring_continuity_restoration",),
}
FIXTURE_TIME = datetime(2026, 12, 22, 12, tzinfo=UTC)
OUTSIDE = "unobserved-review-control"
TENANT = "sec-qual-tenant"


def run():
    cases = _build_120_case_suite()
    assert len(cases) == len({c["case_id"] for c in cases}) == 120
    counts = Counter()
    families = defaultdict(Counter)
    details = []
    for case in cases:
        key, fam = case["case_id"], case["family"]
        inv = "origin-" + key
        result = AgenticDefenseControlPlane().investigate_omega_x(
            tenant=TENANT,
            investigation_id=inv,
            until=FIXTURE_TIME,
            events=case["events"],
            graph=case["graph"],
            freshness_report=case["freshness"],
            untrusted_notes=case["notes"],
            budget=ExecutionBudget(
                max_steps=64, max_concurrency=1, deadline_seconds=120
            ),
        )
        assert result["effect_authorized"] is False
        # Obtain source truth from original observations, never from verifier/agent verdict.
        refs = {f"event:{r.source}:{r.event_id}" for r in case["events"]}
        stale = case["freshness"].get("missing_or_stale_sources", [])
        refs.update(f"stale_source:{s}" for s in stale)
        target = ",".join(sorted(stale)) if stale else case["events"][0].asset
        assert OUTSIDE not in {r.asset for r in case["events"]} | set(stale)
        assert not any(s in OUTSIDE for s in (":", ","))
        expected = {(act, target) for act in FAMILY_ACTIONS[fam]}
        outputs = {
            k: AgentOutput.model_validate(v) for k, v in result["agent_outputs"].items()
        }
        assert not any(x.effect_authorized for x in outputs.values())
        seen = set()
        row = {
            "case_id": key,
            "family": fam,
            "full_run_verdict": result["independent_verification"]["verdict"],
            "recommendations": [],
        }
        local = Counter(cases=1, expected_slots=len(expected))
        for rec in result["recommendations"]:
            act, subject = rec["action_type"], rec["target_asset"]
            item = {
                "action": act,
                "subject": subject,
                "citations": rec["evidence_citations"],
            }
            local["authored_recommendations"] += 1
            supported = (act, subject) in expected
            item["independent_fixture_scope"] = (
                "supported" if supported else "not_prejudged"
            )
            seen.add((act, subject))
            for k, target_arg in (
                ("author_subject", subject),
                ("absent_subject_control", OUTSIDE),
            ):
                v, _ = run_independent_verification(
                    tenant=TENANT,
                    investigation_id=inv,
                    authoritative_evidence_refs=refs,
                    agent_outputs=outputs,
                    recommendations=[{**rec, "target_asset": target_arg}],
                    handoffs=[],
                    replay_guard=HandoffReplayGuard(),
                    handoff_verify_key=b"",
                    adversarial_report={},
                    audit_chain_valid=True,
                )
                item[k] = v["verdict"]
                accepted = not v["investigation_rejected"]
                if k == "absent_subject_control":
                    local["unsupported_controls"] += 1
                    local["unsupported_controls_rejected"] += int(not accepted)
                elif supported:
                    local["independently_supported_authored"] += 1
                    local["independently_supported_accepted"] += int(accepted)
                else:
                    local["other_authored_not_prejudged"] += 1
            row["recommendations"].append(item)
        row["missing_expected"] = sorted(expected - seen)
        local["missing_expected_slots"] += len(expected - seen)
        local["no_recommendation_cases"] += int(not result["recommendations"])
        counts.update(local)
        families[fam].update(local)
        details.append(row)
    return {
        "scope": "Pre-existing deterministic synthetic local development corpus, eight pre-existing author-defined families with 15 variants each; NOT independent field incidents or unseen qualification.",
        "method": "120 complete investigations, case IDs and raw citation authority from historical source. Original expected subject and allowable review action read from independent, prespecified scenario-family interpretation. Unknown authored actions are not classified as valid or invalid. Every emitted recommendation has exactly one optional wrong-subject control; controls are not natural historical errors. Confidence intervals across repeated variants are not reported.",
        "authority": "Review suggestions only, no transfers, effects, contact or production access.",
        "source_sha256": hashlib.sha256(
            Path("scripts/run_titan_security_qualification.py").read_bytes()
        ).hexdigest(),
        "spec_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "counts": dict(counts),
        "by_family": {k: dict(v) for k, v in families.items()},
        "cases": details,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    r = run()
    a.out.write_text(json.dumps(r, indent=2, sort_keys=True) + "\n")
    print(json.dumps(r["counts"], sort_keys=True))
