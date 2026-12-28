"""Multi-modal, topology- and time-aware causal RCA over authenticated observations.

Preserves strict fail-closed dependency pinning, explicit uncertainty, and zero
effect authority. Never claims causal proof from statistical correlation alone.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from backend.entity_resolution import DependencyEdge, HierarchicalEntityGraph
from backend.evaluation.causal_rca_engine import tarjan_scc
from backend.security_ingest import AnySecurityEvent


def graph_pin(tenant: str, edges) -> str:
    return hashlib.sha256(json.dumps([tenant, sorted(edges)], separators=(",", ":")).encode()).hexdigest()


def approved_edges(tenant: str, graph: dict[str, Any] | None) -> set[tuple[str, str]] | None:
    """Validate the same topology contract before network, impact or triage inference."""
    if graph is None:
        return None
    if not isinstance(graph, dict) or not isinstance(graph.get("edges"), list):
        raise ValueError("invalid dependency graph")
    return _verified_edges(tenant, graph["edges"], graph.get("expected_pin"))


def _verified_edges(tenant: str, edges, expected_pin: str | None) -> set[tuple[str, str]]:
    if (len(edges) > 4096 or any(
        not isinstance(edge, (list, tuple)) or len(edge) != 2
        or not all(isinstance(v, str) and 0 < len(v) <= 96 for v in edge)
        or edge[0] == edge[1] for edge in edges
    )):
        raise ValueError("invalid dependency or event window")
    normalized = {tuple(edge) for edge in edges}
    if len(normalized) != len(edges) or graph_pin(tenant, normalized) != expected_pin:
        raise ValueError("unverified dependencies")
    return normalized


def _transitive_callers(
    target: str,
    rev_adj: dict[str, set[str]],
    failed_edges: set[tuple[str, str]],
    max_depth: int = 3,
) -> tuple[set[str], set[str]]:
    """Return (direct_failed_callers, indirect_failed_callers) without cycle amplification."""
    direct: set[str] = set()
    indirect: set[str] = set()
    visited = {target}
    queue: deque[tuple[str, int]] = deque([(target, 0)])
    while queue:
        node, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for caller in rev_adj.get(node, ()):
            if (caller, node) not in failed_edges or caller in visited:
                continue
            visited.add(caller)
            if depth == 0:
                direct.add(caller)
            else:
                indirect.add(caller)
            queue.append((caller, depth + 1))
    return direct, indirect


def _connected_components(nodes: set[str], edges: set[tuple[str, str]]) -> list[list[str]]:
    """Partition anomalous services into weakly connected subgraphs over approved edges."""
    undir: dict[str, set[str]] = defaultdict(set)
    for u, v in edges:
        if u in nodes and v in nodes:
            undir[u].add(v)
            undir[v].add(u)
    seen: set[str] = set()
    comps: list[list[str]] = []
    for node in sorted(nodes):
        if node in seen:
            continue
        comp: list[str] = []
        q = deque([node])
        seen.add(node)
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in sorted(undir.get(cur, ())):
                if nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        comps.append(sorted(comp))
    return comps


def rank(
    events: list[AnySecurityEvent],
    *,
    tenant: str,
    until: datetime,
    edges,
    expected_pin: str,
    expected_sources: set[str] | frozenset[str] | None = None,
    entity_graph: HierarchicalEntityGraph | None = None,
) -> dict[str, Any]:
    """Rank competing root-cause hypotheses over an independently pinned topology graph.

    A failed caller corroborates a dependency only along an approved directed edge
    and when the dependency's onset does not post-date the caller failure.
    """
    if len(events) > 10000 or until.tzinfo is None:
        raise ValueError("invalid dependency or event window")
    graph = _verified_edges(tenant, edges, expected_pin)

    fwd_adj: dict[str, set[str]] = defaultdict(set)
    rev_adj: dict[str, set[str]] = defaultdict(set)
    for caller, callee in graph:
        fwd_adj[caller].add(callee)
        rev_adj[callee].add(caller)

    evidence: dict[str, dict[str, AnySecurityEvent]] = defaultdict(dict)
    starts: dict[str, datetime] = {}
    changes: dict[str, list[AnySecurityEvent]] = defaultdict(list)
    failures: list[AnySecurityEvent] = []
    healthy_edges: set[tuple[str, str]] = set()
    seen: set[tuple[str, str]] = set()
    observed_sources: set[str] = set()

    for event in events:
        key = (event.source, event.event_id)
        if (key in seen or event.tenant != tenant
                or not until - timedelta(minutes=5) <= event.observed < until):
            raise ValueError("invalid RCA observation")
        seen.add(key)
        observed_sources.add(event.source)
        edge = (event.asset, event.peer)

        if event.kind == "trace" and edge in graph:
            if event.outcome == "failure":
                failures.append(event)
            elif event.outcome == "success":
                healthy_edges.add(edge)
            continue

        # Track change/deployment/config correlation events
        if (event.action in ("config_change", "deployment_change", "iam_change", "rbac_change")
                or getattr(event, "change_id", None) is not None):
            changes[event.asset].append(event)

        is_local_degradation = (
            (event.kind in ("metric", "log") and event.outcome == "failure")
            or (event.kind == "network" and edge in graph and (
                (event.loss_ratio or 0.0) >= 0.1
                or (event.latency_ms or 0.0) >= 500.0
                or (event.action == "ddos_signal" and event.outcome == "failure")
            ))
            or (event.kind == "endpoint" and (event.severity or 0) >= 8)
            or (event.kind in ("cloud", "kubernetes") and event.outcome == "failure")
        )
        if is_local_degradation:
            group = evidence[event.asset]
            prior = group.get(event.kind)
            if prior is None or (event.observed, key) < (prior.observed, (prior.source, prior.event_id)):
                group[event.kind] = event
            starts[event.asset] = min(starts.get(event.asset, event.observed), event.observed)

    callers: dict[str, set[str]] = defaultdict(set)
    valid_failed_edges: set[tuple[str, str]] = set()
    mixed: set[str] = set()
    for trace in failures:
        if trace.peer not in starts or trace.observed < starts[trace.peer]:
            continue
        if (trace.asset, trace.peer) in healthy_edges:
            mixed.add(trace.peer)
        else:
            callers[trace.peer].add(trace.asset)
            valid_failed_edges.add((trace.asset, trace.peer))

    missing_sources = sorted(expected_sources - observed_sources) if expected_sources else []

    # Condense directed topology into Strongly Connected Components (Tarjan O(|V|+|E|))
    # so cyclic service dependencies never distort transitive attribution or explanation.
    all_graph_nodes = sorted({u for u, _ in graph} | {v for _, v in graph} | set(evidence))
    sccs = tarjan_scc(all_graph_nodes, fwd_adj)
    node_to_scc: dict[str, int] = {}
    scc_members: dict[int, list[str]] = {}
    for sid, comp in enumerate(sccs):
        scc_members[sid] = comp
        for n in comp:
            node_to_scc[n] = sid

    # Use exactly the same symptom components for both attribution and reporting.
    # A trace-only caller may have no local degradation; its *target* always
    # has an observed onset. Direct traces take priority within that component,
    # not in a separate incident elsewhere in the same evaluation window.
    components = _connected_components(set(evidence), graph)
    traced_targets = {target for _, target in valid_failed_edges}
    cofailure_eligible = {
        service for comp in components if traced_targets.isdisjoint(comp) for service in comp
    }
    earliest_global = min(starts.values(), default=until)
    total_anomalous = max(1, len(evidence))
    results: list[dict[str, Any]] = []
    for service, signals in evidence.items():
        kinds = sorted(signals)
        direct_callers, indirect_callers = _transitive_callers(service, rev_adj, valid_failed_edges)
        # Ensure direct callers match temporal check
        direct_callers &= callers[service]
        # Check whether this service is downstream-explained by a failing dependency
        # (either via failed trace edge or verified pinned-graph co-failure not contradicted by healthy traces)
        explained_by = sorted(
            dep for dep in fwd_adj.get(service, ())
            if dep in starts
            and node_to_scc.get(dep) != node_to_scc.get(service)
            and (service, dep) not in healthy_edges
            and (
                ((service, dep) in valid_failed_edges and starts[dep] <= starts[service])
                or (service in cofailure_eligible and starts[dep] <= starts[service] + timedelta(seconds=5))
            )
        )
        cofailing_callers = sorted(
            c for c in rev_adj.get(service, ())
            if c in starts
            and node_to_scc.get(c) != node_to_scc.get(service)
            and (c, service) not in healthy_edges
            and service in cofailure_eligible
            and starts[service] <= starts[c] + timedelta(seconds=5)
        )
        # Check change/deployment precedence (within observation window up to onset)
        corroborating_changes = [
            ev for ev in changes.get(service, ())
            if ev.observed <= starts[service] + timedelta(seconds=5)
        ]
        if "network" in signals:
            hypothesis = "network_degradation"
        elif corroborating_changes:
            hypothesis = "change_or_config_regression"
        elif "endpoint" in signals or "cloud" in signals or "kubernetes" in signals:
            hypothesis = "security_or_platform_anomaly"
        else:
            hypothesis = "service_degradation"

        # Preserve exact integer support contract while adding continuous evidence-weighted quality_score
        base_support = len(kinds) + int(bool(direct_callers))
        quality_score = (
            float(len(kinds))
            + 1.0 * len(direct_callers)
            + 0.85 * len(cofailing_callers)
            + 0.4 * len(indirect_callers)
            + (0.6 if corroborating_changes else 0.0)
            - (1.1 if explained_by and "network" not in signals and not corroborating_changes else 0.0)
            - (0.5 if service in mixed else 0.0)
        )
        citations = sorted(
            {(e.source, e.event_id) for e in signals.values()}
            | {(c.source, c.event_id) for c in corroborating_changes}
        )
        all_aff_callers = sorted(set(callers[service]) | set(cofailing_callers))
        supporting_obs = [f"{k}:{signals[k].action}" for k in kinds] + [
            f"caller_corroboration:{c}" for c in all_aff_callers
        ] + [f"change:{c.action}" for c in corroborating_changes]
        contradicting_obs: list[str] = []
        if explained_by:
            contradicting_obs.append(f"downstream_explained_by:{','.join(explained_by)}")
        if service in mixed:
            contradicting_obs.append("mixed_healthy_and_failing_traces")
        svc_scc = scc_members.get(node_to_scc.get(service, -1), [service])
        if len(svc_scc) > 1:
            dep_consistency = f"condensed_scc_cycle({','.join(svc_scc)})"
        elif explained_by:
            dep_consistency = f"partially_explained_by_downstream({','.join(explained_by)})"
        elif all_aff_callers or indirect_callers:
            dep_consistency = f"corroborated_by_callers(direct={len(all_aff_callers)},indirect={len(indirect_callers)})"
        elif not rev_adj.get(service) and not fwd_adj.get(service):
            dep_consistency = "call_graph_blind_spot_isolated_node"
        else:
            dep_consistency = "topology_consistent"

        temp_consistency = (
            "earliest_or_concurrent_onset"
            if starts[service] <= earliest_global + timedelta(seconds=5)
            else f"delayed_onset(+{(starts[service] - earliest_global).total_seconds():.1f}s)"
        )
        expl_cov = round(min(1.0, (1 + len(all_aff_callers) + len(indirect_callers)) / total_anomalous), 4)
        conf_lims: list[str] = []
        if missing_sources:
            conf_lims.append(f"missing_sources:{','.join(missing_sources)}")
        if base_support < 2:
            conf_lims.append("single_modality_low_corroboration")
        if service in mixed:
            conf_lims.append("contradictory_healthy_trace_edges")

        results.append({
            "service": service,
            "observed": kinds,
            "onset": starts[service].isoformat(),
            "citations": citations,
            "affected_callers": all_aff_callers,
            "indirect_callers": sorted(indirect_callers),
            "downstream_explained_by": explained_by,
            "change_correlated": bool(corroborating_changes),
            "mixed_traces": service in mixed,
            "hypothesis": hypothesis,
            "support": base_support,
            "quality_score": round(quality_score, 4),
            "supporting_observations": supporting_obs,
            "contradicting_observations": contradicting_obs,
            "modalities_available": kinds,
            "missing_evidence": missing_sources,
            "dependency_consistency": dep_consistency,
            "temporal_consistency": temp_consistency,
            "explanation_coverage": expl_cov,
            "confidence_limitations": conf_lims,
        })

    results.sort(key=lambda row: (-row["quality_score"], -row["support"], row["onset"], row["service"]))
    top_names = [row["service"] for row in results[:3]]
    for row in results:
        row["alternative_causes"] = [s for s in top_names if s != row["service"]]

    # Multi-incident separation across disjoint subgraphs in approved topology
    by_svc = {row["service"]: row for row in results}
    independent_incidents = []
    for idx, comp in enumerate(components, 1):
        comp_rows = sorted(
            (by_svc[s] for s in comp),
            key=lambda row: (-row["support"], -row["quality_score"], row["onset"], row["service"]),
        )
        comp_uncertain = (
            comp_rows[0]["support"] < 2
            or comp_rows[0]["mixed_traces"]
            or (len(comp_rows) > 1 and comp_rows[0]["support"] == comp_rows[1]["support"]
                and abs(comp_rows[0]["quality_score"] - comp_rows[1]["quality_score"]) < 0.25)
        )
        independent_incidents.append({
            "incident_index": idx,
            "services": comp,
            "lead_service": comp_rows[0]["service"],
            "hypothesis": comp_rows[0]["hypothesis"],
            "state": "insufficient_evidence" if comp_uncertain else "review",
        })

    # Optional tenant- and validity-scoped hierarchical entity enrichment.
    # Never promotes a host ancestor to an exact container/service root cause.
    shared_infra_failures: list[dict[str, Any]] = []
    entity_scope_by_id: dict[str, str] = {}
    if entity_graph is not None:
        tenant_graph = HierarchicalEntityGraph()
        # Admit nodes first, then project containment onto that exact roster.
        # Registering the original node would reintroduce unresolved or excluded
        # parents via its raw parent IDs. A parent valid for its own observation
        # must also be valid at this child's observation before linking the two.
        until_iso = until.isoformat()
        at = {eid: start.isoformat() for eid, start in starts.items()}
        admitted = {
            eid: node for eid, node in entity_graph.entities.items()
            if node.tenant_id in (None, tenant)
            and entity_graph._is_valid_at(node, at.get(eid, until_iso))
        }
        for eid, node in admitted.items():
            parents = tuple(
                parent for parent in node.parent_ids
                if parent in admitted and entity_graph._is_valid_at(admitted[parent], at.get(eid, until_iso))
            )
            tenant_graph.register_entity(replace(node, parent_ids=parents))
        for u, v in graph:
            if u in tenant_graph.entities and v in tenant_graph.entities:
                tenant_graph.register_dependency(DependencyEdge(u, v, tenant_id=tenant))
        scope_scores = {row["service"]: max(3.5, row["quality_score"] + 3.5) for row in results}
        scope = tenant_graph.classify_failure_scope(scope_scores, anomaly_threshold=3.5)
        shared_infra_failures = scope["shared_infrastructure_failures"]
        for item in shared_infra_failures:
            entity_scope_by_id[item["host_id"]] = "shared_infrastructure_failure"
            for child in item["anomalous_children"]:
                entity_scope_by_id[child] = "co_located_on_shared_host_failure"
        for item in scope["dependency_propagated_symptoms"]:
            entity_scope_by_id.setdefault(item["entity_id"], "dependency_propagated_symptom")
        for item in scope["individual_entity_failures"]:
            entity_scope_by_id.setdefault(item["entity_id"], "individual_entity_failure")
        for row in results:
            svc = row["service"]
            node = tenant_graph.entities.get(svc)
            if node is None:
                row["entity_kind"] = None
                row["entity_parents"] = []
                row["entity_attribution"] = "unregistered"
                row["entity_match_relation"] = "unknown"
            else:
                row["entity_kind"] = node.kind
                row["entity_parents"] = sorted(tenant_graph.parents_of.get(svc, set()))
                row["entity_attribution"] = entity_scope_by_id.get(svc, "individual_entity_failure")
                row["entity_match_relation"] = "exact"

    competing = [
        row["service"] for row in results[1:]
        if results and row["support"] == results[0]["support"]
    ]
    uncertain = (
        not results
        or results[0]["support"] < 2
        or results[0]["mixed_traces"]
        or (len(results) > 1 and results[0]["support"] == results[1]["support"])
    )
    payload: dict[str, Any] = {
        "state": "insufficient_evidence" if uncertain else "review",
        "ranked": results,
        "independent_incidents": independent_incidents,
        "competing_explanations": competing,
        "missing_sources": missing_sources,
        "effect_authorized": False,
    }
    if entity_graph is not None:
        payload["shared_infrastructure_failures"] = shared_infra_failures
    return payload
