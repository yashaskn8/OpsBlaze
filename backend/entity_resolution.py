"""TITAN OMEGA XII Workstream 3: Hierarchical Enterprise Entity Resolution & Granularity Attribution.

Generalized, zero-hardcoding hierarchical entity model supporting:
  physical_or_virtual_host -> container -> service -> application_instance -> process -> database -> endpoint -> operation
plus metric sources and dependency edges supplied independently via inventory or telemetry.

Capabilities:
- Separates entity-mapping correctness from causal root-cause ranking.
- Preserves explicit ambiguity/uncertainty when multiple parent mappings are plausible.
- Distinguishes shared host infrastructure failure (multiple sibling containers/services on the same
  host exhibiting synchronous resource shift) from individual container/service failure and
  dependency-propagated symptoms.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

EntityKind = Literal[
    "host",
    "container",
    "service",
    "application_instance",
    "process",
    "database",
    "endpoint",
    "operation",
]

GRANULARITY_RANK: dict[EntityKind, int] = {
    "host": 1,
    "container": 2,
    "service": 3,
    "application_instance": 4,
    "process": 5,
    "database": 3,
    "endpoint": 6,
    "operation": 7,
}


@dataclass(frozen=True)
class EntityNode:
    entity_id: str
    kind: EntityKind
    parent_ids: tuple[str, ...] = ()
    metric_sources: tuple[str, ...] = ()
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DependencyEdge:
    caller_id: str
    callee_id: str
    protocol: str = "rpc"
    evidence_source: str = "telemetry"


class HierarchicalEntityGraph:
    """Topology & containment graph enabling cross-layer host/container/service attribution."""

    def __init__(self) -> None:
        self.entities: dict[str, EntityNode] = {}
        self.children_of: dict[str, set[str]] = defaultdict(set)
        self.parents_of: dict[str, set[str]] = defaultdict(set)
        self.dep_fwd: dict[str, set[str]] = defaultdict(set)
        self.dep_rev: dict[str, set[str]] = defaultdict(set)
        self.metric_to_entities: dict[str, set[str]] = defaultdict(set)

    def register_entity(self, node: EntityNode) -> None:
        self.entities[node.entity_id] = node
        for p in node.parent_ids:
            self.parents_of[node.entity_id].add(p)
            self.children_of[p].add(node.entity_id)
        for ms in node.metric_sources:
            self.metric_to_entities[ms].add(node.entity_id)

    def register_dependency(self, edge: DependencyEdge) -> None:
        if edge.caller_id != edge.callee_id:
            self.dep_fwd[edge.caller_id].add(edge.callee_id)
            self.dep_rev[edge.callee_id].add(edge.caller_id)

    def resolve_metric_source(self, metric_source: str) -> dict[str, Any]:
        """Resolve a metric source to candidate entity IDs, preserving ambiguity explicitly."""
        direct = sorted(self.metric_to_entities.get(metric_source, set()))
        if not direct:
            # Longest exact entity_id prefix match without hardcoding domain names
            prefix_matches = [
                eid for eid in sorted(self.entities.keys(), key=len, reverse=True)
                if metric_source == eid or metric_source.startswith(f"{eid}_") or metric_source.startswith(f"{eid}:")
            ]
            if prefix_matches:
                best_len = len(prefix_matches[0])
                direct = sorted(e for e in prefix_matches if len(e) == best_len)

        if not direct:
            return {"metric_source": metric_source, "resolved_entities": [], "status": "UNRESOLVED", "ambiguous": True}
        if len(direct) > 1:
            return {"metric_source": metric_source, "resolved_entities": direct, "status": "AMBIGUOUS_MULTI_ENTITY", "ambiguous": True}
        eid = direct[0]
        return {
            "metric_source": metric_source,
            "resolved_entities": [eid],
            "entity_kind": self.entities[eid].kind,
            "parents": sorted(self.parents_of.get(eid, set())),
            "status": "RESOLVED_UNIQUE",
            "ambiguous": False,
        }

    def classify_failure_scope(
        self,
        anomalous_scores: dict[str, float],
        *,
        anomaly_threshold: float = 3.5,
    ) -> dict[str, Any]:
        """Distinguish shared host infrastructure failure, single service/container failure, and propagated symptoms."""
        anomalous = {eid: sc for eid, sc in anomalous_scores.items() if sc >= anomaly_threshold}
        shared_infra_hosts: list[dict[str, Any]] = []
        isolated_service_failures: list[dict[str, Any]] = []
        propagated_symptoms: list[dict[str, Any]] = []

        # 1. Detect shared infrastructure failure: host with >=2 co-located anomalous children
        for eid, node in sorted(self.entities.items()):
            if node.kind == "host":
                kids = sorted(self.children_of.get(eid, set()))
                anom_kids = [k for k in kids if k in anomalous]
                if len(anom_kids) >= 2 and (eid in anomalous or len(anom_kids) / max(1, len(kids)) >= 0.5):
                    shared_infra_hosts.append({
                        "host_id": eid,
                        "host_score": round(anomalous_scores.get(eid, 0.0), 4),
                        "anomalous_children": anom_kids,
                        "total_children": len(kids),
                        "attribution": "shared_infrastructure_failure",
                    })

        shared_host_children = {k for h in shared_infra_hosts for k in h["anomalous_children"]}

        # 2. Classify remaining anomalous entities as individual failure vs dependency-propagated symptom
        for eid, sc in sorted(anomalous.items(), key=lambda kv: (-kv[1], kv[0])):
            if eid in shared_host_children:
                continue
            callees = self.dep_fwd.get(eid, set())
            anom_callees = sorted(c for c in callees if c in anomalous and anomalous[c] >= 0.75 * sc)
            if anom_callees:
                propagated_symptoms.append({
                    "entity_id": eid,
                    "kind": self.entities[eid].kind if eid in self.entities else "unknown",
                    "score": round(sc, 4),
                    "explaining_downstreams": anom_callees,
                    "attribution": "dependency_propagated_symptom",
                })
            else:
                isolated_service_failures.append({
                    "entity_id": eid,
                    "kind": self.entities[eid].kind if eid in self.entities else "unknown",
                    "score": round(sc, 4),
                    "parents": sorted(self.parents_of.get(eid, set())),
                    "attribution": "individual_entity_failure",
                })

        return {
            "shared_infrastructure_failures": shared_infra_hosts,
            "individual_entity_failures": isolated_service_failures,
            "dependency_propagated_symptoms": propagated_symptoms,
            "anomalous_count": len(anomalous),
        }


def evaluate_entity_resolution_suite() -> dict[str, Any]:
    """Qualify hierarchical entity mapping accuracy separately from causal ranking."""
    g = HierarchicalEntityGraph()
    g.register_entity(EntityNode("host-01", "host", metric_sources=("host-01_cpu", "host-01_mem")))
    g.register_entity(EntityNode("host-02", "host", metric_sources=("host-02_cpu",)))
    g.register_entity(EntityNode("ctr-a", "container", parent_ids=("host-01",), metric_sources=("ctr-a_cpu",)))
    g.register_entity(EntityNode("ctr-b", "container", parent_ids=("host-01",), metric_sources=("ctr-b_cpu",)))
    g.register_entity(EntityNode("ctr-c", "container", parent_ids=("host-02",), metric_sources=("ctr-c_cpu",)))
    g.register_entity(EntityNode("svc-api", "service", parent_ids=("ctr-a",), metric_sources=("svc-api_latency",)))
    g.register_entity(EntityNode("svc-pay", "service", parent_ids=("ctr-b",), metric_sources=("svc-pay_latency",)))
    g.register_entity(EntityNode("db-ledger", "database", parent_ids=("ctr-c",), metric_sources=("db-ledger_iops",)))
    g.register_entity(EntityNode("shared-bus", "service", metric_sources=("ambig_metric",)))
    g.register_entity(EntityNode("shared-worker", "service", metric_sources=("ambig_metric",)))
    g.register_dependency(DependencyEdge("svc-api", "svc-pay"))
    g.register_dependency(DependencyEdge("svc-pay", "db-ledger"))

    # 1. Mapping accuracy checks (unique, prefix, ambiguous, unresolved)
    mapping_tests = [
        ("host-01_cpu", "RESOLVED_UNIQUE", ["host-01"]),
        ("ctr-a_cpu", "RESOLVED_UNIQUE", ["ctr-a"]),
        ("db-ledger_connections", "RESOLVED_UNIQUE", ["db-ledger"]),
        ("ambig_metric", "AMBIGUOUS_MULTI_ENTITY", ["shared-bus", "shared-worker"]),
        ("ghost-node_cpu", "UNRESOLVED", []),
    ]
    map_rows = []
    map_ok = 0
    for src, exp_status, exp_ents in mapping_tests:
        res = g.resolve_metric_source(src)
        ok = res["status"] == exp_status and res["resolved_entities"] == exp_ents
        if ok:
            map_ok += 1
        map_rows.append({"metric_source": src, "expected_status": exp_status, "actual": res, "passed": ok})

    # 2. Scope attribution tests: shared host failure vs single container vs propagated symptom
    sc_shared = g.classify_failure_scope({"host-01": 9.2, "ctr-a": 7.5, "ctr-b": 7.1, "ctr-c": 0.4})
    shared_ok = len(sc_shared["shared_infrastructure_failures"]) == 1 and sc_shared["shared_infrastructure_failures"][0]["host_id"] == "host-01"

    sc_prop = g.classify_failure_scope({"svc-api": 6.0, "svc-pay": 7.5, "db-ledger": 9.8})
    prop_ok = (
        any(x["entity_id"] == "db-ledger" for x in sc_prop["individual_entity_failures"])
        and any(x["entity_id"] == "svc-pay" for x in sc_prop["dependency_propagated_symptoms"])
        and any(x["entity_id"] == "svc-api" for x in sc_prop["dependency_propagated_symptoms"])
    )

    sc_single = g.classify_failure_scope({"host-01": 0.8, "ctr-a": 8.9, "ctr-b": 0.5})
    single_ok = (
        len(sc_single["shared_infrastructure_failures"]) == 0
        and len(sc_single["individual_entity_failures"]) == 1
        and sc_single["individual_entity_failures"][0]["entity_id"] == "ctr-a"
    )

    return {
        "schema_version": "titan-omega-xii-entity-resolution-v1",
        "zero_hardcoded_benchmark_names": True,
        "mapping_accuracy": round(map_ok / len(mapping_tests), 4),
        "mapping_tests_passed": map_ok,
        "mapping_tests_total": len(mapping_tests),
        "mapping_results": map_rows,
        "scope_attribution_tests": {
            "shared_host_infrastructure_detected": shared_ok,
            "dependency_propagated_symptom_separated": prop_ok,
            "isolated_container_failure_separated_from_host": single_ok,
            "all_passed": shared_ok and prop_ok and single_ok,
        },
    }
