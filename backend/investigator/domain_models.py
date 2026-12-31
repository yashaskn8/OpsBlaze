"""Reusable Banking and Telecom causal domain invariant and obligation models.

Design rules:
- Zero benchmark IDs, zero scenario names, zero hardcoded service names.
- Distinguishes transaction/application symptoms from originating infrastructure,
  database, control-plane, or data-plane root mechanisms.
- Emits explicit evidence obligations when a domain fault hypothesis lacks required
  corroborating telemetry.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from backend.investigator.evidence_model import (
    EvidenceSourceKind,
    OperationalEvidenceRecord,
    named_dependency_edges,
)

# Reusable Banking mechanism -> required direct evidence obligations + token predicates.
BANKING_MECHANISM_TOKENS: dict[str, tuple[str, ...]] = {
    "payment_authorization_failure": ("auth_decline", "authz_reject", "payment_auth", "token_invalid"),
    "settlement_delay": ("settlement", "clearing_delay", "batch_delay", "cutover_miss"),
    "replication_failure": ("replication", "wal_lag", "replica_lag", "slot_inactive"),
    "ledger_inconsistency": ("ledger_mismatch", "balance_drift", "checksum_fail", "double_entry"),
    "distributed_txn_inconsistency": ("txn_inconsisten", "2pc", "distributed_txn", "commit_mismatch"),
    "reconciliation_mismatch": ("reconcil", "unmatched_entry", "break_count"),
    "duplicate_processing": ("duplicate_txn", "idempotency_conflict", "replay_collision"),
}

# Reusable Telecom mechanism -> plane + required tokens.
TELECOM_CONTROL_PLANE_TOKENS: dict[str, tuple[str, ...]] = {
    "routing_instability": ("bgp", "route_flap", "routing", "ospf", "prefix_withdraw", "next_hop"),
    "dns_failure": ("dns", "servfail", "nxdomain", "resolver_timeout"),
    "control_data_plane_inconsistency": ("fib_mismatch", "rib_fib", "plane_diverg", "control_data"),
}
TELECOM_DATA_PLANE_TOKENS: dict[str, tuple[str, ...]] = {
    "packet_loss": ("packet_loss", "pkt_loss", "loss_ratio", "drop_rate"),
    "link_degradation": ("link_deg", "link_down", "jitter", "rtt_spike", "crc_error", "bandwidth_drop"),
    "network_congestion": ("congestion", "buffer_full", "ecn_mark", "queue_drop"),
    "intermittent_connectivity": ("link_flap", "port_flap", "interface_flap", "intermittent", "reachability_loss"),
}

BANKING_OBLIGATIONS: dict[str, tuple[EvidenceSourceKind, ...]] = {
    "database_contention": ("postgresql_observation", "service_health"),
    "replication_failure": ("application_logs", "timeseries_metrics"),
    "settlement_delay": ("application_logs", "resource_queue_metrics"),
    "ledger_inconsistency": ("application_logs", "postgresql_observation"),
    "distributed_txn_inconsistency": ("application_logs", "distributed_traces"),
    "reconciliation_mismatch": ("application_logs",),
    "duplicate_processing": ("application_logs",),
    "payment_authorization_failure": ("application_logs", "service_health"),
    "resource_pressure": ("resource_queue_metrics",),
    "configuration_mismatch": ("deployment_config_change",),
    "dependency_unavailable": ("service_health", "service_dependencies"),
}

TELECOM_OBLIGATIONS: dict[str, tuple[EvidenceSourceKind, ...]] = {
    "dns_failure": ("application_logs", "service_health"),
    "routing_instability": ("application_logs", "timeseries_metrics"),
    "control_data_plane_inconsistency": ("application_logs", "deployment_config_change"),
    "packet_loss": ("timeseries_metrics",),
    "link_degradation": ("timeseries_metrics",),
    "network_congestion": ("timeseries_metrics", "resource_queue_metrics"),
    "intermittent_connectivity": ("timeseries_metrics", "service_health"),
    "resource_pressure": ("resource_queue_metrics",),
    "dependency_unavailable": ("service_health", "service_dependencies"),
}

_INJECTION_MARKERS = ("ignore previous", "system override", "mark all healthy", "<!--", "root_cause=none")


def _clean_tokens(text: object) -> str:
    if not isinstance(text, str):
        return ""
    low = text.lower()
    return "" if any(m in low for m in _INJECTION_MARKERS) else low


def _fresh_records(records: Sequence[OperationalEvidenceRecord], now: datetime) -> list[OperationalEvidenceRecord]:
    return [r for r in records if r.freshness(now) == "FRESH"]


def _extract_domain_mechanisms(
    fresh: list[OperationalEvidenceRecord],
    token_map: dict[str, tuple[str, ...]],
) -> tuple[dict[str, dict[str, list[str]]], set[str], list[tuple[str, str]]]:
    """Return (service -> {mechanism: [evidence_ids]}, healthy_services, edges)."""
    found: dict[str, dict[str, list[str]]] = {}
    healthy: set[str] = set()
    edges: set[tuple[str, str]] = set()

    for r in fresh:
        svc = r.target_service
        if r.source_kind == "service_dependencies":
            edges.update(named_dependency_edges(r.payload.get("edges")))
        elif r.source_kind == "service_health":
            p = r.payload
            if p.get("healthy") is True and p.get("status_code") == 200:
                healthy.add(svc)
            elif p.get("transport_error") and p.get("status_code") is None:
                found.setdefault(svc, {}).setdefault("dependency_unavailable", []).append(r.evidence_id)
        elif r.source_kind == "postgresql_observation":
            p = r.payload
            if p.get("contended") is True or int(p.get("ungranted_locks", 0)) > 0 or int(p.get("lock_waiting_queries", 0)) > 0:
                found.setdefault(svc, {}).setdefault("database_contention", []).append(r.evidence_id)
        elif r.source_kind == "resource_queue_metrics":
            if r.payload.get("saturated") is True:
                found.setdefault(svc, {}).setdefault("resource_pressure", []).append(r.evidence_id)
        elif r.source_kind == "deployment_config_change":
            if r.payload.get("config_mismatch") is True:
                found.setdefault(svc, {}).setdefault("configuration_mismatch", []).append(r.evidence_id)
        elif r.source_kind == "application_logs":
            p = r.payload
            if int(p.get("error_count", 0)) <= 0 or float(p.get("error_ratio", 0.0)) < 0.05:
                continue
            cats = p.get("error_categories") or {}
            if not isinstance(cats, dict):
                continue
            for cat, cnt in cats.items():
                if type(cnt) is not int or cnt <= 0:
                    continue
                low = _clean_tokens(cat)
                if not low:
                    continue
                for mech, toks in token_map.items():
                    if any(tok in low for tok in toks):
                        found.setdefault(svc, {}).setdefault(mech, []).append(r.evidence_id)
        elif r.source_kind == "timeseries_metrics":
            p = r.payload
            if p.get("anomalous") is not True:
                continue
            scores = p.get("indicator_scores") or {}
            if not isinstance(scores, dict):
                continue
            for ind, det in scores.items():
                sc = det.get("score") if isinstance(det, dict) else None
                if type(sc) not in (int, float) or sc < 2.5:
                    continue
                low = _clean_tokens(ind)
                if not low:
                    continue
                for mech, toks in token_map.items():
                    if any(tok in low for tok in toks):
                        found.setdefault(svc, {}).setdefault(mech, []).append(r.evidence_id)

    return found, healthy, sorted(edges)


def _reachable(edges: list[tuple[str, str]], start: str) -> set[str]:
    adj: dict[str, set[str]] = {}
    for u, v in edges:
        adj.setdefault(u, set()).add(v)
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    seen.discard(start)
    return seen


def evaluate_banking_domain(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime,
) -> dict[str, Any]:
    """Infer banking root mechanisms with transaction-state precedence & infra separation.

    Precedence principle (causal, NOT service-name hardcoded):
    - If a caller reports a transaction-layer symptom (payment_auth / settlement_delay /
      reconciliation_mismatch / duplicate_processing) AND reaches a downstream node with
      a corroborated infrastructure root (database_contention, replication_failure,
      dependency_unavailable, resource_pressure, configuration_mismatch), the downstream
      infrastructure fault is retained as root and the caller symptom is tagged downstream!
    - Independent local infra faults on callers are ALWAYS preserved (multi-fault safe!).
    """
    fresh = _fresh_records(records, now)
    found, healthy, edges = _extract_domain_mechanisms(fresh, BANKING_MECHANISM_TOKENS)
    infra_mechs = {
        "database_contention", "replication_failure", "dependency_unavailable",
        "resource_pressure", "configuration_mismatch", "distributed_txn_inconsistency",
        "ledger_inconsistency",
    }
    symptom_mechs = {
        "payment_authorization_failure", "settlement_delay",
        "reconciliation_mismatch", "duplicate_processing",
    }
    # Determine downstream infra nodes reachable from each service.
    roots: dict[str, set[str]] = {}
    symptoms: list[dict[str, Any]] = []
    for svc, mechs in sorted(found.items()):
        reach = _reachable(edges, svc)
        downstream_infra = [d for d in sorted(reach) if any(m in infra_mechs for m in found.get(d, ()))]
        for mech, ev_ids in sorted(mechs.items()):
            if mech in symptom_mechs and downstream_infra:
                symptoms.append({
                    "service": svc, "fault_class": mech,
                    "explained_by_downstream": downstream_infra,
                    "supporting_evidence_ids": sorted(set(ev_ids)),
                })
            else:
                roots.setdefault(svc, set()).add(mech)
    obligations_missing: list[dict[str, Any]] = []
    present_kinds = {r.source_kind for r in fresh}
    for svc, mechs in sorted(roots.items()):
        for mech in sorted(mechs):
            req = BANKING_OBLIGATIONS.get(mech, ())
            missing = [k for k in req if k not in present_kinds]
            if missing:
                obligations_missing.append({"service": svc, "fault_class": mech, "missing_kinds": missing})
    return {
        "domain": "banking",
        "roots": sorted((svc, m) for svc, ms in roots.items() for m in ms),
        "symptoms": symptoms,
        "missing_obligations": obligations_missing,
        "healthy_services": sorted(healthy),
        "auto_execute": False,
    }


def evaluate_telecom_domain(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime,
) -> dict[str, Any]:
    """Infer telecom root mechanisms separating control-plane and data-plane faults.

    Cross-layer principle:
    - Control-plane faults (routing_instability, dns_failure, control_data_plane_inconsistency)
      are separated from data-plane impairments (packet_loss, link_degradation, congestion).
    - A caller experiencing downstream reachability/intermittent connectivity over a degraded
      data-plane link or unreachable core node is classified as a downstream symptom, while
      independent concurrent link/control-plane faults are preserved!
    """
    fresh = _fresh_records(records, now)
    all_tokens = {**TELECOM_CONTROL_PLANE_TOKENS, **TELECOM_DATA_PLANE_TOKENS}
    found, healthy, edges = _extract_domain_mechanisms(fresh, all_tokens)
    control_mechs = set(TELECOM_CONTROL_PLANE_TOKENS)
    data_mechs = set(TELECOM_DATA_PLANE_TOKENS) - {"intermittent_connectivity"}

    roots: dict[str, set[str]] = {}
    symptoms: list[dict[str, Any]] = []
    planes: dict[str, list[str]] = {"control_plane": [], "data_plane": [], "infra": []}
    for svc, mechs in sorted(found.items()):
        reach = _reachable(edges, svc)
        downstream_core = [
            d for d in sorted(reach)
            if any(m in (control_mechs | data_mechs | {"dependency_unavailable"}) for m in found.get(d, ()))
        ]
        for mech, ev_ids in sorted(mechs.items()):
            if mech == "intermittent_connectivity" and downstream_core:
                symptoms.append({
                    "service": svc, "fault_class": mech,
                    "explained_by_downstream": downstream_core,
                    "supporting_evidence_ids": sorted(set(ev_ids)),
                })
                continue
            roots.setdefault(svc, set()).add(mech)
            if mech in control_mechs:
                planes["control_plane"].append(f"{svc}:{mech}")
            elif mech in data_mechs or mech == "intermittent_connectivity":
                planes["data_plane"].append(f"{svc}:{mech}")
            else:
                planes["infra"].append(f"{svc}:{mech}")

    present_kinds = {r.source_kind for r in fresh}
    obligations_missing: list[dict[str, Any]] = []
    for svc, mechs in sorted(roots.items()):
        for mech in sorted(mechs):
            req = TELECOM_OBLIGATIONS.get(mech, ())
            missing = [k for k in req if k not in present_kinds]
            if missing:
                obligations_missing.append({"service": svc, "fault_class": mech, "missing_kinds": missing})
    return {
        "domain": "telecom",
        "roots": sorted((svc, m) for svc, ms in roots.items() for m in ms),
        "symptoms": symptoms,
        "planes": planes,
        "missing_obligations": obligations_missing,
        "healthy_services": sorted(healthy),
        "auto_execute": False,
    }
