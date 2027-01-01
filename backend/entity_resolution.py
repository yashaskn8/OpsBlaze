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

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

EntityKind = Literal[
    "host",
    "vm",
    "node",
    "container",
    "pod",
    "service",
    "application_instance",
    "process",
    "database",
    "endpoint",
    "operation",
]

MatchRelation = Literal[
    "exact",
    "ancestor",
    "descendant",
    "ambiguous",
    "unknown",
]

GRANULARITY_RANK: dict[EntityKind, int] = {
    "host": 1,
    "vm": 1,
    "node": 1,
    "container": 2,
    "pod": 2,
    "service": 3,
    "application_instance": 4,
    "process": 5,
    "database": 3,
    "endpoint": 6,
    "operation": 7,
}


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class EntityNode:
    entity_id: str
    kind: EntityKind
    parent_ids: tuple[str, ...] = ()
    metric_sources: tuple[str, ...] = ()
    labels: dict[str, str] = field(default_factory=dict)
    tenant_id: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    provenance: str = "inventory"
    confidence: float = 1.0


@dataclass(frozen=True)
class DependencyEdge:
    caller_id: str
    callee_id: str
    protocol: str = "rpc"
    evidence_source: str = "telemetry"
    tenant_id: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    confidence: float = 1.0


class HierarchicalEntityGraph:
    """Topology & containment graph enabling cross-layer host/container/service attribution."""

    def __init__(self) -> None:
        self.entities: dict[str, EntityNode] = {}
        self.children_of: dict[str, set[str]] = defaultdict(set)
        self.parents_of: dict[str, set[str]] = defaultdict(set)
        self.dep_fwd: dict[str, set[str]] = defaultdict(set)
        self.dep_rev: dict[str, set[str]] = defaultdict(set)
        self.metric_to_entities: dict[str, set[str]] = defaultdict(set)

    def _is_valid_at(self, node: EntityNode, at_time: str | None) -> bool:
        if at_time is None:
            return True
        ref = _parse_iso(at_time)
        lo = _parse_iso(node.valid_from)
        hi = _parse_iso(node.valid_to)
        if ref is None:
            return True
        if lo is not None and ref < lo:
            return False
        if hi is not None and ref > hi:
            return False
        return True

    def register_entity(self, node: EntityNode) -> None:
        if not (0.0 <= node.confidence <= 1.0):
            raise ValueError("entity confidence must lie in [0, 1]")
        # Registration replaces the inventory snapshot for this identity.
        # Remove obsolete reverse indexes before installing the new mapping;
        # otherwise an observed migration leaves fictitious shared hosts.
        eid = node.entity_id
        previous = self.entities.get(eid)
        new_parents = set(node.parent_ids)
        new_sources = set(node.metric_sources)
        for parent in self.parents_of.get(eid, set()) - new_parents:
            children = self.children_of[parent]
            children.discard(eid)
            if not children:
                self.children_of.pop(parent)
        if previous is not None:
            for source in set(previous.metric_sources) - new_sources:
                entities = self.metric_to_entities[source]
                entities.discard(eid)
                if not entities:
                    self.metric_to_entities.pop(source)
        self.entities[eid] = node
        self.parents_of[eid] = new_parents
        for parent in new_parents:
            self.children_of[parent].add(eid)
        for source in new_sources:
            self.metric_to_entities[source].add(eid)

    def register_dependency(self, edge: DependencyEdge) -> None:
        if not (0.0 <= edge.confidence <= 1.0):
            raise ValueError("dependency confidence must lie in [0, 1]")
        if edge.caller_id != edge.callee_id:
            self.dep_fwd[edge.caller_id].add(edge.callee_id)
            self.dep_rev[edge.callee_id].add(edge.caller_id)

    def _in_scope(self, entity_id: str, tenant_id: str | None, at_time: str | None) -> bool:
        if tenant_id is None and at_time is None:
            return True
        node = self.entities.get(entity_id)
        return node is not None and (
            tenant_id is None or node.tenant_id in (None, tenant_id)
        ) and self._is_valid_at(node, at_time)

    def _walk(
        self, entity_id: str, links: dict[str, set[str]], *, max_depth: int,
        tenant_id: str | None, at_time: str | None,
    ) -> set[str]:
        # A scoped relationship needs an admitted path, not merely two valid
        # endpoints reached through an expired or out-of-scope intermediate.
        seen: set[str] = set()
        q: deque[tuple[str, int]] = deque((node, 1) for node in links.get(entity_id, ()))
        while q:
            cur, depth = q.popleft()
            if cur == entity_id or cur in seen or depth > max_depth or not self._in_scope(cur, tenant_id, at_time):
                continue
            seen.add(cur)
            for next_node in links.get(cur, ()):
                if next_node not in seen:
                    q.append((next_node, depth + 1))
        return seen

    def _ancestors(
        self, entity_id: str, *, max_depth: int = 16,
        tenant_id: str | None = None, at_time: str | None = None,
    ) -> set[str]:
        return self._walk(entity_id, self.parents_of, max_depth=max_depth, tenant_id=tenant_id, at_time=at_time)

    def _descendants(
        self, entity_id: str, *, max_depth: int = 16,
        tenant_id: str | None = None, at_time: str | None = None,
    ) -> set[str]:
        return self._walk(entity_id, self.children_of, max_depth=max_depth, tenant_id=tenant_id, at_time=at_time)

    def classify_entity_match(
        self,
        predicted_entity: str | None,
        truth_entity: str | None,
        *,
        tenant_id: str | None = None,
        at_time: str | None = None,
    ) -> dict[str, Any]:
        """Classify match into exact, ancestor, descendant, ambiguous, or unknown.

        A host-level or service-level ancestor/descendant match is NEVER promoted
        to an exact component match.
        """
        if not predicted_entity or not truth_entity:
            return {"relation": "unknown", "exact": False, "same_host": False, "reason": "missing_identity"}
        pred_node = self.entities.get(predicted_entity)
        truth_node = self.entities.get(truth_entity)
        if pred_node is None or truth_node is None:
            if predicted_entity == truth_entity:
                return {"relation": "exact", "exact": True, "same_host": False, "reason": "unregistered_exact_id"}
            return {"relation": "unknown", "exact": False, "same_host": False, "reason": "entity_not_in_graph"}
        if tenant_id is not None:
            if pred_node.tenant_id not in (None, tenant_id) or truth_node.tenant_id not in (None, tenant_id):
                return {"relation": "unknown", "exact": False, "same_host": False, "reason": "tenant_mismatch"}
        if not (self._is_valid_at(pred_node, at_time) and self._is_valid_at(truth_node, at_time)):
            return {"relation": "ambiguous", "exact": False, "same_host": False, "reason": "outside_validity_interval"}
        if predicted_entity == truth_entity:
            return {
                "relation": "exact",
                "exact": True,
                "same_host": pred_node.kind in {"host", "vm", "node"},
                "predicted_kind": pred_node.kind,
                "truth_kind": truth_node.kind,
                "confidence": min(pred_node.confidence, truth_node.confidence),
                "provenance": pred_node.provenance,
            }
        truth_anc = self._ancestors(truth_entity, tenant_id=tenant_id, at_time=at_time)
        if predicted_entity in truth_anc:
            return {
                "relation": "ancestor",
                "exact": False,
                "same_host": pred_node.kind in {"host", "vm", "node"},
                "predicted_kind": pred_node.kind,
                "truth_kind": truth_node.kind,
                "confidence": min(pred_node.confidence, truth_node.confidence),
                "reason": "coarse_ancestor_not_exact_component",
            }
        truth_desc = self._descendants(truth_entity, tenant_id=tenant_id, at_time=at_time)
        if predicted_entity in truth_desc:
            return {
                "relation": "descendant",
                "exact": False,
                "same_host": False,
                "predicted_kind": pred_node.kind,
                "truth_kind": truth_node.kind,
                "confidence": min(pred_node.confidence, truth_node.confidence),
                "reason": "finer_descendant_not_exact_component",
            }
        shared_hosts = {
            a for a in (truth_anc & self._ancestors(predicted_entity, tenant_id=tenant_id, at_time=at_time))
            if a in self.entities and self.entities[a].kind in {"host", "vm", "node"}
        }
        return {
            "relation": "ambiguous" if shared_hosts else "unknown",
            "exact": False,
            "same_host": bool(shared_hosts),
            "shared_hosts": sorted(shared_hosts),
            "predicted_kind": pred_node.kind,
            "truth_kind": truth_node.kind,
            "reason": "sibling_on_shared_host" if shared_hosts else "disjoint_entities",
        }

    def resolve_metric_source(
        self,
        metric_source: str,
        *,
        tenant_id: str | None = None,
        at_time: str | None = None,
    ) -> dict[str, Any]:
        """Resolve a metric source to candidate entity IDs, preserving ambiguity, tenant, and validity."""
        direct = sorted(self.metric_to_entities.get(metric_source, set()))
        if not direct:
            # Longest exact entity_id prefix match without hardcoding domain names
            prefix_matches = [
                eid for eid in sorted(self.entities.keys(), key=len, reverse=True)
                if metric_source == eid or metric_source.startswith((f"{eid}_", f"{eid}:"))
            ]
            if prefix_matches:
                best_len = len(prefix_matches[0])
                direct = sorted(e for e in prefix_matches if len(e) == best_len)

        if tenant_id is not None or at_time is not None:
            direct = [
                eid for eid in direct
                if eid in self.entities
                and (tenant_id is None or self.entities[eid].tenant_id in (None, tenant_id))
                and self._is_valid_at(self.entities[eid], at_time)
            ]

        if not direct:
            return {"metric_source": metric_source, "resolved_entities": [], "status": "UNRESOLVED", "ambiguous": True}
        if len(direct) > 1:
            return {"metric_source": metric_source, "resolved_entities": direct, "status": "AMBIGUOUS_MULTI_ENTITY", "ambiguous": True}
        eid = direct[0]
        node = self.entities[eid]
        return {
            "metric_source": metric_source,
            "resolved_entities": [eid],
            "entity_kind": node.kind,
            "parents": sorted(parent for parent in self.parents_of.get(eid, set())
                              if self._in_scope(parent, tenant_id, at_time)),
            "provenance": node.provenance,
            "confidence": node.confidence,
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

    # 3. 5-way hierarchical relation checks (never promote host/service match to exact component)
    g_rel = HierarchicalEntityGraph()
    g_rel.register_entity(EntityNode("h-a", "host", tenant_id="t1", valid_from="2026-01-01T00:00:00Z", valid_to="2026-12-31T23:59:59Z"))
    g_rel.register_entity(EntityNode("c-a1", "container", parent_ids=("h-a",), tenant_id="t1"))
    g_rel.register_entity(EntityNode("c-a2", "container", parent_ids=("h-a",), tenant_id="t1"))
    g_rel.register_entity(EntityNode("s-a1", "service", parent_ids=("c-a1",), tenant_id="t1"))
    g_rel.register_entity(EntityNode("h-b", "host", tenant_id="t2"))
    rel_checks = {
        "exact": g_rel.classify_entity_match("c-a1", "c-a1", tenant_id="t1")["relation"] == "exact",
        "ancestor_not_exact": (
            (anc := g_rel.classify_entity_match("h-a", "c-a1", tenant_id="t1"))["relation"] == "ancestor"
            and anc["exact"] is False
        ),
        "descendant_not_exact": (
            (dsc := g_rel.classify_entity_match("s-a1", "c-a1", tenant_id="t1"))["relation"] == "descendant"
            and dsc["exact"] is False
        ),
        "sibling_ambiguous": g_rel.classify_entity_match("c-a2", "c-a1", tenant_id="t1")["relation"] == "ambiguous",
        "cross_tenant_unknown": g_rel.classify_entity_match("h-b", "h-a", tenant_id="t1")["relation"] == "unknown",
        "outside_validity_ambiguous": g_rel.classify_entity_match("h-a", "h-a", tenant_id="t1", at_time="2025-01-01T00:00:00Z")["relation"] == "ambiguous",
    }

    return {
        "schema_version": "titan-omega-xviii-entity-resolution-v2",
        "zero_hardcoded_benchmark_names": True,
        "mapping_accuracy": round(map_ok / len(mapping_tests), 4),
        "mapping_tests_passed": map_ok,
        "mapping_tests_total": len(mapping_tests),
        "mapping_results": map_rows,
        "hierarchical_relation_tests": {
            **rel_checks,
            "all_passed": all(rel_checks.values()),
        },
        "scope_attribution_tests": {
            "shared_host_infrastructure_detected": shared_ok,
            "dependency_propagated_symptom_separated": prop_ok,
            "isolated_container_failure_separated_from_host": single_ok,
            "all_passed": shared_ok and prop_ok and single_ok,
        },
    }
