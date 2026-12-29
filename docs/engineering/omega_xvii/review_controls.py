"""Synthetic source-binding controls. Role names exercise graph handling, not agent accuracy."""
import json
from collections import Counter
from datetime import UTC, datetime
from itertools import combinations
from time import process_time

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from backend.collaborative_intelligence import EvidenceGraph, GraphEvidenceBinding

NOW = datetime(2026, 1, 1, tzinfo=UTC)
EXPECTED = {
    "same_observation": ("suspicious_security_observation", 1, 1),
    "distinct_records_same_source": ("suspicious_security_observation", 2, 1),
    "different_origins": ("suspicious_security_observation", 2, 2),
    "inconsistent_alias": ("review_required", 0, 0),
    "unavailable_role": ("review_required", 1, 1),
    "opposite_findings": ("contradicted", 1, 2),
    "expired_inputs": ("unknown", 2, 2),
}


def inspect_pair(left: str, right: str, case: str):
    graph = EvidenceGraph(tenant="demo", investigation_id="check")
    same = case in {"same_observation", "inconsistent_alias"}
    source = "first" if case in {"same_observation", "distinct_records_same_source"} else "second"
    graph.bind_primary_evidence([
        GraphEvidenceBinding("a", "one", "svc", "metric", NOW, "first"),
        GraphEvidenceBinding("b", "one" if same else "two", "svc", "metric", NOW, source),
    ])
    for role, ref in ((left, "a"), (right, "b")):
        contradict = case == "opposite_findings" and role == right
        graph.add_node(node_id=role, kind="agent_finding", source_agent=role, asset="svc",
                       data={"citations": [ref]},
                       category="operational_failure" if contradict else "suspicious_observation")
    result = graph.review_assets(
        cutoff=NOW, freshness_status="STALE" if case == "expired_inputs" else "FRESH",
        role_statuses={left: "completed", right: "failed" if case == "unavailable_role" else "completed"},
    )
    asset = result["assets"][0]
    if result["effect_authorized"] or asset["effect_authorized"] or result["independence_proven"]:
        raise AssertionError("graph cannot authorize or certify independence")
    return asset["outcome"], asset["suspicious_records"], len(asset["distinct_source_ids"])


if __name__ == "__main__":
    start = process_time()
    counts = {case: Counter() for case in EXPECTED}
    for pair in combinations(sorted(ALL_ANALYTICAL_AGENT_CONTRACTS), 2):
        for case, expected in EXPECTED.items():
            actual = inspect_pair(*pair, case)
            counts[case]["matched" if actual == expected else "mismatched"] += 1
    print(json.dumps({"outcomes": counts, "expectations": EXPECTED, "cpu_s": process_time() - start}))
