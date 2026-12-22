"""Phase 8 cross-source incident correlation engine.

Replaces naive same-asset grouping with temporal windowing, normalized identity
matching, pinned dependency-graph component grouping, competing-incident
separation, alert deduplication without evidence loss, and independent
correlation quality evaluation.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from backend.security_ingest import AnySecurityEvent
from backend.security_rca import graph_pin


def _validate_graph(tenant: str, graph: dict | None) -> set[tuple[str, str]]:
    if not graph:
        return set()
    edges = graph.get("edges")
    expected_pin = graph.get("expected_pin")
    if not isinstance(edges, list) or not isinstance(expected_pin, str):
        raise ValueError("invalid correlation dependency graph")
    edge_set = {tuple(e) for e in edges}
    if len(edge_set) != len(edges) or graph_pin(tenant, edge_set) != expected_pin:
        raise ValueError("unverified correlation dependency graph")
    return edge_set


def _is_relevant_alert(ev: AnySecurityEvent) -> bool:
    if ev.outcome == "failure":
        return True
    if ev.action in ("deny", "rate_limit", "ddos_signal", "tunnel_signal", "privilege",
                     "process_anomaly", "file_integrity", "policy_violation", "pod_exec",
                     "rbac_change", "iam_change", "config_change", "deployment_change"):
        return True
    if (ev.loss_ratio or 0.0) >= 0.1 or (ev.severity or 0) >= 7:
        return True
    return False


def correlate_incidents(
    events: list[AnySecurityEvent],
    *,
    tenant: str,
    window_seconds: int = 300,
    graph: dict | None = None,
) -> dict[str, Any]:
    """Group related alerts across time and verified dependencies without inventing edges.

    Deduplicates repeated alerts of the same (asset, source, action, outcome) signature
    while preserving 100% of underlying event IDs as evidence citations.
    """
    if not 1 <= window_seconds <= 3600 or len(events) > 10000:
        raise ValueError("invalid correlation window or event count")
    edges = _validate_graph(tenant, graph)

    relevant: list[AnySecurityEvent] = []
    for ev in events:
        if ev.tenant != tenant:
            raise ValueError("cross-tenant event rejected in correlation")
        if _is_relevant_alert(ev):
            relevant.append(ev)

    if not relevant:
        return {
            "tenant": tenant,
            "total_input_events": len(events),
            "relevant_alerts": 0,
            "deduplicated_signatures": 0,
            "incident_count": 0,
            "alert_volume_reduction": 0.0,
            "evidence_retained_ratio": 1.0,
            "incidents": [],
            "effect_authorized": False,
        }

    relevant.sort(key=lambda e: (e.observed, e.asset, e.source, e.event_id))
    max_gap = timedelta(seconds=window_seconds)

    # Exact O(N) Union-Find connected components:
    # (1) Within each asset, consecutive sorted events within max_gap connect linearly.
    # (2) Across each verified edge (u, v), a two-pointer sweep over sorted lists connects
    #     all cross-asset pairs within max_gap in O(|u| + |v|) instead of O(N^2)!
    n = len(relevant)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    by_asset: dict[str, list[int]] = defaultdict(list)
    for idx, ev in enumerate(relevant):
        by_asset[ev.asset].append(idx)

    for idxs in by_asset.values():
        for k in range(len(idxs) - 1):
            a, b = idxs[k], idxs[k + 1]
            if relevant[b].observed - relevant[a].observed <= max_gap:
                _union(a, b)

    seen_pairs: set[tuple[str, str]] = set()
    for u, v in edges:
        pair = (u, v) if u < v else (v, u)
        if pair in seen_pairs or u not in by_asset or v not in by_asset:
            continue
        seen_pairs.add(pair)
        lu, lv = by_asset[u], by_asset[v]
        i = j = 0
        while i < len(lu) and j < len(lv):
            tu = relevant[lu[i]].observed
            tv = relevant[lv[j]].observed
            if abs(tu - tv) <= max_gap:
                _union(lu[i], lv[j])
            if tu <= tv:
                i += 1
            else:
                j += 1

    groups: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        groups[_find(idx)].append(idx)

    incidents: list[dict[str, Any]] = []
    retained_ids: set[tuple[str, str]] = set()
    total_dedup_sigs = 0

    for comp_indices in groups.values():
        comp_events = [relevant[k] for k in comp_indices]

        # Deduplicate identical alert signatures while retaining ALL raw event IDs!
        sig_map: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
        for ev in comp_events:
            sig = (ev.asset, ev.source, ev.action, ev.outcome)
            sig_map[sig].append(ev.event_id)
            retained_ids.add((ev.source, ev.event_id))
        total_dedup_sigs += len(sig_map)

        assets = sorted({e.asset for e in comp_events})
        sources = sorted({e.source for e in comp_events})
        kinds = sorted({e.kind for e in comp_events})
        used_edges = sorted(
            [u, v] for u, v in edges if u in assets and v in assets
        )
        timeline = [
            {
                "observed": e.observed.isoformat(),
                "asset": e.asset,
                "source": e.source,
                "kind": e.kind,
                "action": e.action,
                "outcome": e.outcome,
                "event_id": e.event_id,
            }
            for e in comp_events[:25]
        ]

        # Confidence reflects multi-source corroboration & verified topology linkage; never 1.0 certainty.
        confidence = min(0.95, round(0.40 + 0.15 * len(sources) + 0.10 * len(used_edges) + 0.05 * min(4, len(kinds)), 3))
        uncertainty: list[str] = []
        if len(sources) < 2:
            uncertainty.append("single_source_only")
        if len(assets) > 1 and not used_edges:
            uncertainty.append("unverified_cross_asset_link")
        if any(e.outcome == "unknown" for e in comp_events):
            uncertainty.append("contains_unknown_outcomes")

        explanation = (
            f"Grouped {len(comp_events)} alert(s) into {len(sig_map)} unique signature(s) "
            f"across assets {assets} from sources {sources}"
            + (f" linked by verified dependencies {used_edges}" if used_edges else "")
            + f" spanning {(comp_events[-1].observed - comp_events[0].observed).total_seconds():.0f}s."
        )
        incidents.append({
            "incident_id": f"corr-{len(incidents) + 1:03d}",
            "assets": assets,
            "sources": sources,
            "kinds": kinds,
            "verified_edges": used_edges,
            "start": comp_events[0].observed.isoformat(),
            "end": comp_events[-1].observed.isoformat(),
            "raw_alert_count": len(comp_events),
            "deduplicated_signatures": [
                {"asset": a, "source": s, "action": act, "outcome": out, "count": len(ids), "event_ids": ids}
                for (a, s, act, out), ids in sorted(sig_map.items())
            ],
            "evidence_citations": sorted((e.source, e.event_id) for e in comp_events),
            "timeline": timeline,
            "confidence": confidence,
            "uncertainty": uncertainty,
            "explanation": explanation,
        })

    reduction = 1.0 - (len(incidents) / len(relevant)) if len(relevant) > 0 else 0.0
    retained_ratio = len(retained_ids) / len(relevant)
    return {
        "tenant": tenant,
        "total_input_events": len(events),
        "relevant_alerts": len(relevant),
        "deduplicated_signatures": total_dedup_sigs,
        "incident_count": len(incidents),
        "alert_volume_reduction": round(reduction, 4),
        "evidence_retained_ratio": round(retained_ratio, 4),
        "incidents": incidents,
        "effect_authorized": False,
    }


def evaluate_correlation(
    predicted_clusters: list[set[str]],
    truth_clusters: list[set[str]],
) -> dict[str, float]:
    """Compute pairwise precision, recall, and F1 over independently adjudicated incident groups."""
    def pairs(clusters: list[set[str]]) -> set[tuple[str, str]]:
        out: set[tuple[str, str]] = set()
        for c in clusters:
            items = sorted(c)
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    out.add((items[i], items[j]))
        return out

    p_pairs = pairs(predicted_clusters)
    t_pairs = pairs(truth_clusters)
    if not p_pairs and not t_pairs:
        return {"pairwise_precision": 1.0, "pairwise_recall": 1.0, "pairwise_f1": 1.0}
    tp = len(p_pairs & t_pairs)
    prec = tp / len(p_pairs) if p_pairs else 0.0
    rec = tp / len(t_pairs) if t_pairs else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0
    return {
        "pairwise_precision": round(prec, 4),
        "pairwise_recall": round(rec, 4),
        "pairwise_f1": round(f1, 4),
    }
