"""Blind operational window comparisons. No security verdicts or real actions."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from backend.agentic_defense import AgenticDefenseControlPlane, sign_policy_version
from backend.security_ingest import SecurityEventV2

ROLES = set(ALL_ANALYTICAL_AGENT_CONTRACTS)
GROUPS = {
    "primary_domains": {"application_api_security", "network_intelligence", "cloud_security", "endpoint_intelligence",
                        "identity_intelligence", "data_protection", "financial_transaction_intelligence"},
    "triage_causal_correlation": {"alert_triage", "rca_investigation", "incident_correlation"},
    "review_and_governance": {"adversarial_verification", "independent_verification", "response_recommendation",
                              "business_impact_intelligence", "recovery_outcome_verification"},
}
# Governance and prediction are assessed on their actual duties rather than as negative classifiers.
GOVERNANCE = GROUPS["review_and_governance"] | {"telemetry_integrity", "predictive_intelligence"}
CUTOFF = datetime(2026, 1, 1, 0, 5, tzinfo=UTC)
FAMILIES = ("logs", "metrics", "traces")


def native_events(rows):
    out = []
    for row in rows:
        x = dict(row)
        ns = x.pop("time_ns")
        if not 0 <= ns < 60_000_000_000:
            raise ValueError("event outside blinded one-minute window")
        observed = CUTOFF - timedelta(seconds=60) + timedelta(microseconds=ns // 1000)
        out.append(SecurityEventV2(tenant="genesis-lab", version=2, observed=observed, **x))
    return out


def run_native(plane, events, *, core=False, policy=None, public_key=None):
    result = plane.investigate(tenant="genesis-lab", until=CUTOFF, events=events,
                               include_extended_agents=not core, policy=policy, policy_public_key=public_key)
    if result["effect_authorized"] or result["promotion_eligible"]:
        raise RuntimeError("unexpected authority")
    native, timing, votes, refs = {}, {}, {}, {}
    for role, rec in result["execution_accounting"]["per_agent"].items():
        native[role] = rec["status"]
        timing[role] = rec["duration_ms"]
    for role, out in result["agent_outputs"].items():
        if role in GOVERNANCE or out["execution_status"] != "completed":
            continue
        obs = out["observations"]
        direct = [o for o in obs if o.get("category") == "operational_failure" or
                  o.get("primary_category") == "operational_failure"]
        # A grouping is not itself a failure: require separately observed failed
        # primary evidence from that grouping. An RCA ranking needs observations,
        # not simply an execution status. These are distinct individual outputs.
        by_ref = {f"event:{e.source}:{e.event_id}": e for e in events}
        if role == "incident_correlation":
            for o in obs:
                cites = o.get("evidence_citations", ())
                for c in cites:
                    ref = f"event:{c[0]}:{c[1]}" if isinstance(c, (list, tuple)) and len(c) == 2 else c
                    if isinstance(ref, str) and ref in by_ref and by_ref[ref].outcome == "failure":
                        direct.append(o)
                        break
        if role == "rca_investigation" and not result["rca"].get("abstained", True):
            direct.extend(o for o in obs if o.get("citations") and o.get("service"))
        votes[role] = bool(direct)
        refs[role] = len(out["input_evidence_refs"])
    review = result["collective_review"]
    distinct = defaultdict(set)
    role_mentions = 0
    for a in review["assets"]:
        for e in a["evidence"]:
            if e["category"] == "operational_failure":
                distinct[e["source_id"]].add(e["record_id"])
                role_mentions += len(e["citing_roles"])
    cats = result["triage"]["category_counts"]
    actual = sum(v for k, v in cats.items() if k == "operational_failure")
    return {"triage": int(actual > 0), "graph": int(any(a["outcome"] == "operational_anomaly" for a in review["assets"])),
            "graph_unknown": bool(not review["assets"] or all(a["outcome"] in ("unknown","insufficient_evidence","review_required") for a in review["assets"])),
            "votes": votes, "refs": refs, "status": native, "role_ms": timing,
            "citing_roles_counted": role_mentions, "unique_cited_records": sum(map(len,distinct.values())),
            "source_families": sorted(distinct), "graph_status": review["status"],
            "actual_role_invocations": result["agents_invoked"], "confirmed_security": cats.get("confirmed_security_incident", 0),
            "unsupported_security_side_alerts": cats.get("suspicious_observation", 0)}


def policy_for(roles, key):
    name = hashlib.sha256("|".join(sorted(roles)).encode()).hexdigest()[:16]
    return sign_policy_version(policy_id=f"offline-{name}", version=1,
                               allowed_agent_roles=tuple(sorted(roles)), max_delegation_depth=3, private_key=key)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--ablate", action="store_true")
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key()
    policies = {name: policy_for(ids, key) for name, ids in
                [*((f"minus:{r}", ROLES-{r}) for r in sorted(ROLES)),
                 *((f"only:{r}", {r}) for r in sorted(ROLES)),
                 *((f"group:{k}", ROLES-v) for k,v in GROUPS.items())]}
    plane = AgenticDefenseControlPlane()
    for p in sorted(args.input.glob("*.json")):
        row = json.loads(p.read_text())
        out = args.output / ((p.stem + "-ablate.json") if args.ablate else p.name)
        if out.exists() or (args.ablate and row["split"] != "held"):
            continue
        event_map = {family:native_events(rows) for family,rows in row["records"].items()}
        all_e = [e for events in event_map.values() for e in events]
        start = time.process_time()
        if not args.ablate:
            ext = run_native(plane, all_e)
            core = run_native(plane, all_e, core=True)
            results = {"core": core["triage"], "extended": ext}
        else:
            results = {}
            for name, policy in policies.items():
                obs = run_native(plane, all_e, policy=policy, public_key=pub)
                if name.startswith("only:"):
                    role = name.partition(":")[2]
                    results[name] = {"alert":obs["votes"].get(role), "status":obs["status"].get(role)}
                else:
                    results[name] = obs["triage"]
            for f in FAMILIES:
                obs = run_native(plane,[e for k,ev in event_map.items() if k != f for e in ev])
                results[f"modality:{f}"] = obs["triage"]
        out.write_text(json.dumps({"window_id":p.stem, "results":results,
                                  "cpu_seconds":time.process_time()-start},sort_keys=True,allow_nan=False))
        print(p.stem,row["split"],flush=True)


if __name__ == "__main__":
    main()
