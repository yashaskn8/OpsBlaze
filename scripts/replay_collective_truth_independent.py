"""Execute public, pre-existing controlled fixtures, independent of fixture outcomes.

One shared input roster. Model output receipts contain no fixture truth. Verify the
fixture roster and source identity again when comparing baseline and candidate.
"""

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import TypeAdapter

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
from scripts.qualify_omega_xiii_agents import FIXED_TIME, TENANT

DOMAINS = (
    "network_intelligence",
    "identity_intelligence",
    "endpoint_intelligence",
    "application_api_security",
    "cloud_security",
    "data_protection",
    "financial_transaction_intelligence",
)
ALL = tuple(ALL_ANALYTICAL_AGENT_CONTRACTS)


def digest(obj):
    return hashlib.sha256(
        json.dumps(
            TypeAdapter(Any).dump_python(obj, mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def kwargs(f, graph):
    return {
        "tenant": TENANT,
        "until": FIXED_TIME,
        "graph": graph,
        "events": f.events,
        "api_observations": f.api_observations,
        "data_observations": f.data_observations,
        "financial_transactions": f.financial_transactions,
        "cloud_configs": f.cloud_configs,
        "service_accounts": f.service_accounts,
        "freshness_report": f.freshness_report,
        "asset_criticality": BANKING_ASSET_CRITICALITY,
    }


def extract(r):
    if (
        r.get("effect_authorized") is not False
        or r.get("promotion_eligible") is not False
    ):
        raise ValueError("analytical authority invariant violated")
    acc = r["execution_accounting"]["per_agent"]
    out = r["agent_outputs"]
    for role, o in out.items():
        if (
            o["agent_id"] != role
            or o["effect_authorized"] is not False
            or o["audit_id"] not in acc[role]["audit_ids"]
        ):
            raise ValueError("role result not bound to an actual execution")
    triage = r["triage"]
    evidence = r["evidence_graph"]
    review = r.get("collective_review")
    domain = {}
    for role in DOMAINS:
        if role not in out:
            continue
        o = out[role]
        domain[role] = {
            "status": o["execution_status"],
            "suspicious": sum(
                x.get("category") == "suspicious_observation" for x in o["observations"]
            ),
            "operational": sum(
                x.get("category") == "operational_failure" for x in o["observations"]
            ),
            "citations": len(set(o["input_evidence_refs"])),
            "observations": len(o["observations"]),
        }
    return {
        "status_by_role": {k: v["status"] for k, v in acc.items()},
        "tools_by_role": {
            k: v["tool_calls"] for k, v in acc.items() if v["tool_calls"]
        },
        "triage_suspicious": bool(
            triage.get("category_counts", {}).get("suspicious_observation", 0)
        )
        if acc.get("alert_triage", {}).get("status") == "completed"
        else None,
        "triage_assets": {
            a["asset"]: a.get("primary_category")
            for a in triage.get("prioritized_queue", [])
        },
        "domains": domain,
        "domain_positive_any": any(x["suspicious"] for x in domain.values())
        if domain
        else None,
        "abstained": r["abstention"].get("abstained"),
        "verification": r["independent_verification"].get("verdict"),
        "verified_citations": r["independent_verification"].get(
            "verified_citation_count"
        ),
        "total_citations": r["independent_verification"].get("total_citation_count"),
        "recommendations": [
            [a["target_asset"], a["action_type"]] for a in r["recommendations"]
        ],
        "disagreements": evidence.get("disagreement_count"),
        "graph_nodes": evidence.get("node_count"),
        "graph_edges": evidence.get("edge_count"),
        "reciprocal_handoff_count": len(r.get("authenticated_handoffs", [])),
        "collective_review": review,
        "effect_authorized": False,
        "promotion_eligible": False,
    }


def run(mode, outfile, prefix=None):
    prior = {}
    if prefix is not None:
        raw_prefix = prefix.read_bytes()
        if (
            mode != "reference"
            or hashlib.sha256(raw_prefix).hexdigest()
            != "93704623f6cc6e7de498e5a6b1ee61d070871fe01f0f18ad5cf010bb57b6fb18"
        ):
            raise ValueError("only the previously sealed ten-row partial is reusable")
        for line in raw_prefix.splitlines():
            r = json.loads(line)
            k = (r["configuration"], r["case_id"])
            if k in prior:
                raise ValueError("duplicate partial receipt")
            prior[k] = r
    source = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    fs = build_banking_qualification_fixtures(tenant=TENANT, until=FIXED_TIME)
    if len(fs) != 14 or len({f.scenario_id for f in fs}) != 14:
        raise ValueError("unexpected fixed fixture population")
    key = Ed25519PrivateKey.generate()
    if mode == "reference":
        configs = [
            ("isolated_triage", ("alert_triage",), True),
            ("core12", ALL, False),
            ("extended19", ALL, True),
        ]
        configs += [("domain_only_" + d, (d,), True) for d in DOMAINS]
    else:
        configs = [
            (
                "candidate_fusion",
                tuple(
                    x
                    for x in ALL
                    if x not in {"adversarial_verification", "independent_verification"}
                ),
                True,
            ),
            (
                "candidate_plus_contradiction",
                tuple(x for x in ALL if x != "independent_verification"),
                True,
            ),
            ("full_candidate", ALL, True),
        ]
    graph = banking_pinned_graph(TENANT)
    with outfile.open("x") as fh:
        for name, roles, extended in configs:
            pol = sign_policy_version(
                policy_id="qualified-replay",
                version=1,
                allowed_agent_roles=roles,
                max_delegation_depth=4,
                private_key=key,
            )
            for f in fs:
                inputs = kwargs(f, graph)
                ident = digest(inputs)
                previous = prior.pop((name, f.scenario_id), None)
                if previous is not None:
                    if (
                        previous["input_sha256"] != ident
                        or previous["triage_assets"]
                        or previous["effect_authorized"] is not False
                    ):
                        raise ValueError("partial receipt not reusable")
                    fh.write(
                        json.dumps(previous, sort_keys=True, allow_nan=False) + "\n"
                    )
                    continue
                t = time.perf_counter()
                c = time.process_time()
                result = AgenticDefenseControlPlane().investigate(
                    **inputs,
                    investigation_id="inv-" + f.scenario_id,
                    include_extended_agents=extended,
                    policy=pol,
                    policy_public_key=key.public_key(),
                    budget=ExecutionBudget(max_concurrency=2, max_steps=64),
                )
                row = extract(result)
                allowed = set(roles)
                if any(
                    s != "skipped"
                    for role, s in row["status_by_role"].items()
                    if role not in allowed
                ):
                    raise ValueError("signed isolation violation")
                fh.write(
                    json.dumps(
                        {
                            "source_tree": source,
                            "case_id": f.scenario_id,
                            "input_sha256": ident,
                            "configuration": name,
                            "wall_seconds": time.perf_counter() - t,
                            "process_cpu_seconds": time.process_time() - c,
                            **row,
                        },
                        sort_keys=True,
                        allow_nan=False,
                    )
                    + "\n"
                )
                fh.flush()
        if prior:
            raise ValueError("unconsumed partial references")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("reference", "candidate"))
    p.add_argument("out", type=Path)
    p.add_argument("--resume-prefix", type=Path)
    a = p.parse_args()
    run(a.mode, a.out, a.resume_prefix)
