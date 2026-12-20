"""Rank competing hypotheses from already authenticated observations."""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta

from backend.security_ingest import SecurityEvent


def graph_pin(tenant, edges):
    return hashlib.sha256(json.dumps([tenant, sorted(edges)], separators=(",", ":")).encode()).hexdigest()


def rank(events: list[SecurityEvent], *, tenant, until, edges, expected_pin):
    """A failed caller may corroborate a dependency only on an approved directed edge."""
    if (len(events) > 10000 or len(edges) > 4096 or until.tzinfo is None
            or any(not isinstance(edge, (list, tuple)) or len(edge) != 2
                   or not all(isinstance(v, str) and 0 < len(v) <= 96 for v in edge)
                   or edge[0] == edge[1] for edge in edges)):
        raise ValueError("invalid dependency or event window")
    graph = {tuple(edge) for edge in edges}
    if len(graph) != len(edges) or graph_pin(tenant, graph) != expected_pin:
        raise ValueError("unverified dependencies")
    evidence, starts = defaultdict(dict), {}
    failures, healthy, seen = [], set(), set()
    for event in events:
        key = event.source, event.event_id
        if (key in seen or event.tenant != tenant
                or not until - timedelta(minutes=5) <= event.observed < until):
            raise ValueError("invalid RCA observation")
        seen.add(key)
        edge = event.asset, event.peer
        if event.kind == "trace" and edge in graph:
            if event.outcome == "failure":
                failures.append(event)
            elif event.outcome == "success":
                healthy.add(edge)
        elif ((event.kind in ("metric", "log") and event.outcome == "failure")
              or (event.kind == "network" and edge in graph and (event.loss_ratio or 0) >= .1)):
            group = evidence[event.asset]
            prior = group.get(event.kind)
            if prior is None or (event.observed, key) < (prior.observed, (prior.source, prior.event_id)):
                group[event.kind] = event
            starts[event.asset] = min(starts.get(event.asset, event.observed), event.observed)

    callers = defaultdict(set)
    mixed = set()
    for trace in failures:
        if trace.peer not in starts or trace.observed < starts[trace.peer]:
            continue
        if (trace.asset, trace.peer) in healthy:
            mixed.add(trace.peer)
        else:
            callers[trace.peer].add(trace.asset)
    results = []
    for service, signals in evidence.items():
        kinds = sorted(signals)
        results.append({"service": service, "observed": kinds, "onset": starts[service].isoformat(),
                        "citations": sorted((e.source, e.event_id) for e in signals.values()),
                        "affected_callers": sorted(callers[service]), "mixed_traces": service in mixed,
                        "hypothesis": "network_degradation" if "network" in signals else "service_degradation",
                        "support": len(kinds) + bool(callers[service])})
    results.sort(key=lambda row: (-row["support"], row["onset"], row["service"]))
    uncertain = (not results or results[0]["support"] < 2 or results[0]["mixed_traces"]
                 or (len(results) > 1 and results[0]["support"] == results[1]["support"]))
    return {"state": "insufficient_evidence" if uncertain else "review", "ranked": results,
            "effect_authorized": False}
