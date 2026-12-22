"""Multi-modal, topology- and time-aware causal RCA over authenticated observations.

Preserves strict fail-closed dependency pinning, explicit uncertainty, and zero
effect authority. Never claims causal proof from statistical correlation alone.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from datetime import datetime, timedelta
from typing import Any

from backend.security_ingest import AnySecurityEvent


def graph_pin(tenant: str, edges) -> str:
    return hashlib.sha256(json.dumps([tenant, sorted(edges)], separators=(",", ":")).encode()).hexdigest()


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
) -> dict[str, Any]:
    """Rank competing root-cause hypotheses over an independently pinned topology graph.

    A failed caller corroborates a dependency only along an approved directed edge
    and when the dependency's onset does not post-date the caller failure.
    """
    if (len(events) > 10000 or len(edges) > 4096 or until.tzinfo is None
            or any(not isinstance(edge, (list, tuple)) or len(edge) != 2
                   or not all(isinstance(v, str) and 0 < len(v) <= 96 for v in edge)
                   or edge[0] == edge[1] for edge in edges)):
        raise ValueError("invalid dependency or event window")
    graph = {tuple(edge) for edge in edges}
    if len(graph) != len(edges) or graph_pin(tenant, graph) != expected_pin:
        raise ValueError("unverified dependencies")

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
                or event.action == "ddos_signal"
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
            and (service, dep) not in healthy_edges
            and (
                ((service, dep) in valid_failed_edges and starts[dep] <= starts[service])
                or (not valid_failed_edges and starts[dep] <= starts[service] + timedelta(seconds=5))
            )
        )
        cofailing_callers = sorted(
            c for c in rev_adj.get(service, ())
            if c in starts
            and (c, service) not in healthy_edges
            and not valid_failed_edges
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
        results.append({
            "service": service,
            "observed": kinds,
            "onset": starts[service].isoformat(),
            "citations": citations,
            "affected_callers": sorted(set(callers[service]) | set(cofailing_callers)),
            "indirect_callers": sorted(indirect_callers),
            "downstream_explained_by": explained_by,
            "change_correlated": bool(corroborating_changes),
            "mixed_traces": service in mixed,
            "hypothesis": hypothesis,
            "support": base_support,
            "quality_score": round(quality_score, 4),
        })

    results.sort(key=lambda row: (-row["quality_score"], -row["support"], row["onset"], row["service"]))

    # Multi-incident separation across disjoint subgraphs in approved topology
    by_svc = {row["service"]: row for row in results}
    components = _connected_components(set(by_svc), graph)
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
    return {
        "state": "insufficient_evidence" if uncertain else "review",
        "ranked": results,
        "independent_incidents": independent_incidents,
        "competing_explanations": competing,
        "missing_sources": missing_sources,
        "effect_authorized": False,
    }
