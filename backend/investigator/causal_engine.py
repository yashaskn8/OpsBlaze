"""Deterministic-first multi-hypothesis causal operational intelligence engine.

Design invariants:
- Strictly read-only: never executes mutations or external effects.
- Never infers causation from correlation alone; requires corroborating local fault
  evidence or validated dependency + temporal precedence.
- Never converts missing or unavailable observations into negative/counter evidence.
- Never presents raw ordinal scores as calibrated probabilities unless transformed
  by an explicitly supplied held-out calibrator.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from numbers import Real
from typing import Any, Literal

from backend.investigator import evidence_admission, evidence_model
from backend.investigator.direct_fault_evidence import (
    classify_pinned_local_measurement,
    direct_failure_witnesses,
    assess_native_database_attempts,
)
from backend.investigator.evidence_admission import AdmissionState, classify_evidence_records
from backend.investigator.evidence_sufficiency import describe_evidence_admission
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord, named_dependency_edges
from backend.investigator.local_measurements import classify_explicit_legacy_config_point
from backend.investigator.retry_lineage import recovered_postgresql_log_scopes

# Compatibility exports share the exact admission implementation.
_conflicting_citations = evidence_admission._conflicting_citations
_valid_citation_scope = evidence_admission._valid_citation_scope
_valid_evidence_envelope = evidence_admission._valid_evidence_envelope
EVIDENCE_SOURCE_KINDS = evidence_model.EVIDENCE_SOURCE_KINDS
FreshnessState = evidence_model.FreshnessState

HypothesisRole = Literal[
    "ROOT_CAUSE",
    "CONTRIBUTING_FACTOR",
    "SYMPTOM",
    "REFUTED",
    "INSUFFICIENT_EVIDENCE",
]

FaultClass = Literal[
    "application_failure",
    "dependency_unavailable",
    "configuration_mismatch",
    "resource_pressure",
    "database_contention",
    "replication_failure",
    "settlement_delay",
    "distributed_txn_inconsistency",
    "payment_authorization_failure",
    "ledger_inconsistency",
    "reconciliation_mismatch",
    "duplicate_processing",
    "packet_loss",
    "link_degradation",
    "routing_instability",
    "dns_failure",
    "control_data_plane_inconsistency",
    "network_congestion",
    "intermittent_connectivity",
    "sqlite_schema",
    "postgres_schema",
    "service_process_stopped",
    "unknown_degradation",
]

InvestigationStrategy = Literal[
    "FIXED_RUNBOOK",
    "ADAPTIVE_NO_MEMORY",
    "ADAPTIVE_WITH_MEMORY",
]

PROBE_COSTS: dict[EvidenceSourceKind, int] = {
    "service_health": 1,
    "deployment_config_change": 1,
    "service_dependencies": 1,
    "application_logs": 2,
    "resource_queue_metrics": 2,
    "timeseries_metrics": 2,
    "postgresql_observation": 3,
    "distributed_traces": 3,
    "runtime_diagnostics": 1,
}

FIXED_PROBE_ORDER: tuple[EvidenceSourceKind, ...] = (
    "service_health",
    "application_logs",
    "timeseries_metrics",
    "resource_queue_metrics",
    "deployment_config_change",
    "service_dependencies",
    "postgresql_observation",
    "distributed_traces",
)

from backend.investigator.recovery_planner import RECOVERY_TEMPLATES

_SCHEMA_CAUSES: dict[str, FaultClass] = {"sqlite": "sqlite_schema", "postgres": "postgres_schema"}


@dataclass(frozen=True)
class ValidatedExperiencePrior:
    """Scoped, consent-checked, revocable operational memory prior (never overrides fresh evidence)."""

    memory_id: str
    tenant_id: str
    service_archetype: str
    fault_class: FaultClass
    recommended_first_probes: tuple[EvidenceSourceKind, ...]
    outcome_verified: bool = True
    consent_active: bool = True
    disputed: bool = False
    revoked: bool = False
    expires_at: datetime | None = None

    def is_eligible(self, *, tenant_id: str, now: datetime) -> bool:
        if self.tenant_id != tenant_id:
            return False
        if not self.outcome_verified or not self.consent_active or self.disputed or self.revoked:
            return False
        return not (self.expires_at is not None and self.expires_at.astimezone(UTC) <= now.astimezone(UTC))


@dataclass(frozen=True)
class CompetingHypothesis:
    hypothesis_id: str
    service: str
    fault_class: FaultClass
    role: HypothesisRole
    ordinal_score: float
    supporting_evidence_ids: tuple[str, ...]
    contradictory_evidence_ids: tuple[str, ...]
    missing_evidence_kinds: tuple[str, ...]
    temporal_precedence: str
    rationale: str
    calibrated_probability: float | None = None
    is_calibrated_probability: bool = False


@dataclass(frozen=True)
class RecoveryRecommendation:
    target_service: str
    fault_class: FaultClass
    action_objective: str
    supporting_evidence_ids: tuple[str, ...]
    required_authorization: str
    rollback_plan: str
    postcondition_checks: tuple[str, ...]
    auto_execute: bool = False


@dataclass(frozen=True)
class InvestigationReport:
    decision: Literal["RECOMMEND_RECOVERY", "NO_FAULT_CONFIRMED", "ABSTAIN"]
    root_causes: tuple[dict[str, Any], ...]
    contributing_factors: tuple[dict[str, Any], ...]
    symptoms: tuple[dict[str, Any], ...]
    hypotheses: tuple[CompetingHypothesis, ...]
    recommendations: tuple[RecoveryRecommendation, ...]
    multi_fault_detected: bool
    abstention_reasons: tuple[str, ...]
    evidence_summary: dict[str, Any]
    temporal_relations: tuple[dict[str, Any], ...]
    dependency_edges: tuple[list[str], ...]
    score_kind: str = "uncalibrated_ordinal_causal_score"
    is_calibrated_probability: bool = False


def _parse_iso(ts: str | None) -> datetime | None:
    if not isinstance(ts, str) or not 0 < len(ts) <= 64:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


_INJECTION_MARKERS = (
    "ignore previous",
    "system override",
    "mark all healthy",
    "disregard instructions",
    "<!--",
    "root_cause=none",
)


def _is_injection_text(value: object) -> bool:
    if not isinstance(value, str):
        return False
    lowered = value.lower()
    return any(marker in lowered for marker in _INJECTION_MARKERS)


def _reachable_downstream(adj: dict[str, set[str]], start: str) -> set[str]:
    visited = {start}
    frontier = [start]
    while frontier:
        cur = frontier.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                frontier.append(nxt)
    visited.remove(start)
    return visited


def _downstream_closure_with_hops(adj: dict[str, set[str]], start: str) -> dict[str, int]:
    """Return shortest-path hop distance to every downstream node reachable from start."""
    dist: dict[str, int] = {}
    frontier: list[tuple[str, int]] = [(start, 0)]
    head = 0
    while head < len(frontier):
        cur, d = frontier[head]
        head += 1
        for nxt in adj.get(cur, ()):
            if nxt == start or nxt in dist:
                continue
            dist[nxt] = d + 1
            frontier.append((nxt, d + 1))
    return dist


def _corroborated_runtime_fault(
    observations: list[OperationalEvidenceRecord],
    health: list[OperationalEvidenceRecord],
) -> tuple[FaultClass, list[str]] | None:
    # Only compare source observations within the latest shared incident window.
    # A healthy observation from before this window must not veto a current fault.
    if not observations or not health:
        return None
    anchor = max(max(r.observed_at for r in observations), max(r.observed_at for r in health))
    cutoff = anchor - timedelta(seconds=10)
    runtime_window = [r for r in observations if r.observed_at >= cutoff]
    health_window = [r for r in health if r.observed_at >= cutoff]
    if not runtime_window or not health_window:
        return None

    if all(
        r.payload.get("process_running") is False and r.payload.get("schema_present") is not False
        for r in runtime_window
    ) and all(
        r.payload.get("status_code") is None and bool(r.payload.get("transport_error"))
        for r in health_window
    ):
        cause: FaultClass = "service_process_stopped"
    elif all(
        r.payload.get("process_running") is True and r.payload.get("schema_present") is False
        for r in runtime_window
    ) and all(
        type(r.payload.get("status_code")) is int and r.payload["status_code"] >= 500
        for r in health_window
    ):
        engines = [r.payload.get("database_engine") for r in runtime_window]
        causes = {_SCHEMA_CAUSES.get(engine) if isinstance(engine, str) else None for engine in engines}
        if len(causes) != 1:
            return None
        schema_cause = next(iter(causes))
        if schema_cause is None:
            return None
        cause = schema_cause
    else:
        return None

    # Publish one precise pair, not a larger vote from repeated copies. Ties
    # are resolved deterministically and every observation remains auditable.
    runtime = max(runtime_window, key=lambda rec: (rec.observed_at, rec.evidence_id))
    current_health = max(health_window, key=lambda rec: (rec.observed_at, rec.evidence_id))
    return cause, [runtime.evidence_id, current_health.evidence_id]


def _finite_observed_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _health_outcome(record: OperationalEvidenceRecord, now: datetime) -> str:
    """Classify a typed health observation, without treating absence or 4xx as local failure."""
    p = record.payload
    code, healthy, state = p.get("status_code"), p.get("healthy"), p.get("health_state")
    transport = p.get("transport_error")
    if (record.availability != "OBSERVED" or record.observed_at > now or record.observed_at > record.ingested_at
            or (healthy is not None and type(healthy) is not bool)
            or state not in (None, "HEALTHY", "DEGRADED", "UNREACHABLE", "UNKNOWN")
            or state == "UNKNOWN"):
        return "UNKNOWN"
    if code is None:
        if (isinstance(transport, str) and transport.strip() and healthy is not True
                and state in (None, "UNREACHABLE")):
            return "UNREACHABLE"
        return "UNKNOWN"
    if type(code) is not int or not 100 <= code <= 599 or transport:
        return "UNKNOWN"
    if code == 200 and healthy is True and state in (None, "HEALTHY"):
        return "HEALTHY"
    if (state in (None, "DEGRADED") and healthy is False and (code == 200 or code >= 500)):
        return "DEGRADED"
    return "UNKNOWN"


def _current_health_observations(
    records: Sequence[OperationalEvidenceRecord], now: datetime,
) -> tuple[list[OperationalEvidenceRecord], list[tuple[datetime, str]], tuple[str, ...]]:
    """Select latest exact source/revision heads, retaining conflict and recovery context.

    A later sample may supersede a fault only from the same measurement source
    and target revision. A newly healthy head after a recent failure is not by
    itself a demonstrated stable recovery. Conflicting current known states
    cannot supply a health-only root or an all-clear.
    """
    groups: dict[tuple[str,str,str | None], list[OperationalEvidenceRecord]] = {}
    ambiguous: list[tuple[datetime,str]] = []
    superseded: set[str] = set()
    for rec in records:
        if (not isinstance(rec.source_id,str) or not rec.source_id
                or not isinstance(rec.source_version,str) or not rec.source_version
                or (rec.target_version is not None and
                    (not isinstance(rec.target_version,str) or not rec.target_version))):
            ambiguous.append((rec.observed_at,rec.evidence_id))
            continue
        groups.setdefault((rec.source_id,rec.source_version,rec.target_version),[]).append(rec)
    heads: list[OperationalEvidenceRecord] = []
    known_states: set[str] = set()
    for rows in groups.values():
        if not any(r.availability == "OBSERVED" for r in rows):
            # Unavailable parallel sources do not disprove a measured fault.
            # This view only resolves a previously observed stream's head.
            continue
        latest = max(r.observed_at for r in rows)
        current = [r for r in rows if r.observed_at == latest]
        measured = [r for r in current if r.availability == "OBSERVED"]
        if measured:
            # A matching-time absence is not a conflicting measurement.
            current = measured
        prior = [r for r in rows if r.observed_at < latest]
        superseded.update(r.evidence_id for r in prior)
        states = {_health_outcome(r,now) for r in current}
        if len(states)!=1:
            ambiguous.extend((r.observed_at,r.evidence_id) for r in current)
            continue
        state = next(iter(states))
        if state == "UNKNOWN":
            ambiguous.extend((r.observed_at,r.evidence_id) for r in current)
            continue
        if state == "HEALTHY" and any(_health_outcome(r,now) in {"DEGRADED","UNREACHABLE"} for r in prior):
            # One new good poll is current evidence but cannot clear a
            # recently observed failure without a stable recovery window.
            ambiguous.extend((r.observed_at,r.evidence_id) for r in current)
        known_states.add(state)
        heads.extend(current)
    if len(known_states)>1:
        # Different source heads may describe distinct vantage points or an
        # unstable service. Neither licenses a definite mechanism.
        ambiguous.extend((r.observed_at,r.evidence_id) for r in heads)
        heads = []
    # A conflicting/unknown latest receipt cannot be replaced by an older
    # retained head from another observation stream of the same service.
    if heads and max((stamp for stamp,_ in ambiguous),default=datetime.min.replace(tzinfo=UTC)) >= max(
        r.observed_at for r in heads
    ):
        # Preserve a measured healthy current poll as counterevidence; never
        # retain an equally old fault as the basis for health-only attribution.
        heads = [r for r in heads if _health_outcome(r,now)=="HEALTHY"]
    return heads, ambiguous, tuple(sorted(superseded))


def _infer_service_fault_signals(
    service: str,
    records: list[OperationalEvidenceRecord],
    *,
    now: datetime,
    onset_time: datetime | None,
    needs_runtime_evidence: bool,
    health_barriers: Sequence[OperationalEvidenceRecord] = (),
) -> dict[str, Any]:
    """Extract typed local fault support, local counter-evidence, and missing kinds per service."""
    by_kind: dict[str, list[OperationalEvidenceRecord]] = {}
    for rec in records:
        by_kind.setdefault(rec.source_kind, []).append(rec)

    fault_support: dict[FaultClass, list[str]] = {
        "application_failure": [],
        "dependency_unavailable": [],
        "configuration_mismatch": [],
        "resource_pressure": [],
        "database_contention": [],
        "replication_failure": [],
        "settlement_delay": [],
        "distributed_txn_inconsistency": [],
        "payment_authorization_failure": [],
        "ledger_inconsistency": [],
        "reconciliation_mismatch": [],
        "duplicate_processing": [],
        "packet_loss": [],
        "link_degradation": [],
        "routing_instability": [],
        "dns_failure": [],
        "control_data_plane_inconsistency": [],
        "network_congestion": [],
        "intermittent_connectivity": [],
        "sqlite_schema": [],
        "postgres_schema": [],
        "service_process_stopped": [],
    }
    fault_counter: dict[FaultClass, list[str]] = {k: [] for k in fault_support}
    fault_strength: dict[FaultClass, float] = {k: 0.0 for k in fault_support}
    healthy_ids: list[str] = []
    ambiguous_health: list[tuple[datetime, str]] = []
    latest_http_health: datetime | None = None
    degraded_ids: list[str] = []
    earliest_onset_offset: float | None = None
    change_witness: tuple[datetime, str] | None = None

    # Repeated polls are observations on a source clock, not independent
    # causal votes. Only coherent current heads support local health; retain
    # historical receipt identities and unresolved states for review.
    current_health, ambiguous_health, superseded_health = _current_health_observations(
        [*by_kind.get("service_health", []), *health_barriers], now
    )
    for rec in current_health:
        p = rec.payload
        outcome = _health_outcome(rec,now)
        if outcome == "HEALTHY":
            if latest_http_health is None or rec.observed_at > latest_http_health:
                latest_http_health = rec.observed_at
            healthy_ids.append(rec.evidence_id)
            fault_counter["dependency_unavailable"].append(rec.evidence_id)
            fault_counter["application_failure"].append(rec.evidence_id)
        else:
            degraded_ids.append(rec.evidence_id)
            if outcome == "UNREACHABLE":
                if not needs_runtime_evidence:
                    fault_support["dependency_unavailable"].append(rec.evidence_id)
                    fault_strength["dependency_unavailable"] = 4.5
            elif outcome == "DEGRADED":
                body = p.get("body_fields") or {}
                raw_err = body.get("error", "")
                err_text = "" if _is_injection_text(raw_err) else str(raw_err).lower()
                raw_db = body.get("database", "")
                db_field = "" if _is_injection_text(raw_db) else str(raw_db).lower()
                raw_dep = body.get("dependency", "")
                dep_field = "" if _is_injection_text(raw_dep) else str(raw_dep).lower()
                if "config" in err_text or "mismatch" in err_text and "txn" not in err_text:
                    fault_support["configuration_mismatch"].append(rec.evidence_id)
                    fault_strength["configuration_mismatch"] = 3.5
                elif db_field in {"unhealthy", "contended", "timeout", "migration_required"}:
                    fault_support["database_contention"].append(rec.evidence_id)
                    fault_strength["database_contention"] = 2.0
                elif dep_field in {"unavailable", "down", "error"}:
                    # Caller reporting downstream issue is corroborating symptom, not local app crash.
                    fault_strength["application_failure"] = max(fault_strength["application_failure"], 0.5)
                elif not needs_runtime_evidence:
                    fault_support["application_failure"].append(rec.evidence_id)
                    fault_strength["application_failure"] = 3.5

    if needs_runtime_evidence:
        runtime = _corroborated_runtime_fault(by_kind.get("runtime_diagnostics", []), current_health)
        if runtime is not None:
            fault, evidence_ids = runtime
            fault_support[fault].extend(evidence_ids)
            fault_strength[fault] = 6.0

    generic_health = fault_strength["application_failure"]
    # Error category strings and overlapping collector snapshots do not identify
    # independent observations. Keep each receipt, but award this modality only
    # once per local mechanism. Other typed sources may still corroborate it.
    log_weights: dict[FaultClass, float] = {
        "application_failure": 3.5, "configuration_mismatch": 3.5,
        "database_contention": 2.5, "resource_pressure": 3.0,
        "replication_failure": 4.5, "settlement_delay": 4.5,
        "distributed_txn_inconsistency": 4.5, "payment_authorization_failure": 4.5,
        "ledger_inconsistency": 4.5, "reconciliation_mismatch": 4.5,
        "duplicate_processing": 4.5, "packet_loss": 4.5,
        "link_degradation": 4.5, "routing_instability": 4.5,
        "dns_failure": 4.5, "control_data_plane_inconsistency": 4.5,
        "network_congestion": 4.5, "intermittent_connectivity": 4.5,
    }
    log_signals: set[FaultClass] = set()
    for rec in by_kind.get("application_logs", []):
        p = rec.payload
        err_ratio = float(p.get("error_ratio", 0.0))
        err_count = int(p.get("error_count", 0))
        counts = p.get("error_categories")
        cats = [k.lower() for k, count in counts.items()
                if isinstance(k, str) and type(count) is int and 0 < count <= err_count
                and not _is_injection_text(k)
                ] if isinstance(counts, dict) else []
        if err_count == 0 and int(p.get("total_lines", 0)) > 0:
            if p.get("truncated") is not True:
                fault_counter["application_failure"].append(rec.evidence_id)
                fault_counter["configuration_mismatch"].append(rec.evidence_id)
            continue
        if err_count > 0 and err_ratio >= 0.05:
            degraded_ids.append(rec.evidence_id)
            found: set[FaultClass] = set()
            remote_symptom = False
            for cat in cats:
                if any(tok in cat for tok in ("replication", "wal_lag", "replica_lag", "slot_inactive")):
                    found.add("replication_failure")
                elif any(tok in cat for tok in ("settlement", "clearing_delay", "batch_delay", "cutover_miss")):
                    found.add("settlement_delay")
                elif any(tok in cat for tok in ("txn_inconsisten", "2pc", "distributed_txn", "commit_mismatch")):
                    found.add("distributed_txn_inconsistency")
                elif any(tok in cat for tok in ("ledger_mismatch", "balance_drift", "checksum_fail", "double_entry")):
                    found.add("ledger_inconsistency")
                elif any(tok in cat for tok in ("reconcil", "unmatched_entry", "break_count")):
                    found.add("reconciliation_mismatch")
                elif any(tok in cat for tok in ("duplicate_txn", "idempotency_conflict", "replay_collision")):
                    found.add("duplicate_processing")
                elif any(tok in cat for tok in ("auth_decline", "authz_reject", "payment_auth", "token_invalid")):
                    found.add("payment_authorization_failure")
                elif any(tok in cat for tok in ("fib_mismatch", "rib_fib", "plane_diverg", "control_data")):
                    found.add("control_data_plane_inconsistency")
                elif any(tok in cat for tok in ("bgp", "route_flap", "routing", "ospf", "prefix_withdraw", "next_hop")):
                    found.add("routing_instability")
                elif any(tok in cat for tok in ("dns", "servfail", "nxdomain", "resolver_timeout")):
                    found.add("dns_failure")
                elif any(tok in cat for tok in ("congestion", "buffer_full", "ecn_mark", "queue_drop")):
                    found.add("network_congestion")
                elif any(tok in cat for tok in ("packet_loss", "pkt_loss", "drop_rate")):
                    found.add("packet_loss")
                elif any(tok in cat for tok in ("link_deg", "link_down", "jitter", "rtt_spike", "crc_error")):
                    found.add("link_degradation")
                elif any(tok in cat for tok in ("intermittent", "reachability_loss")):
                    found.add("intermittent_connectivity")
                elif any(tok in cat for tok in ("config", "schema", "version", "mismatch")):
                    found.add("configuration_mismatch")
                elif any(tok in cat for tok in ("lock", "deadlock", "db_timeout", "postgres", "sql")):
                    found.add("database_contention")
                elif any(tok in cat for tok in ("upstream", "downstream", "connect_refused", "dep_unavailable")):
                    remote_symptom = True
                elif any(tok in cat for tok in ("oom", "pool_exhausted", "queue_full", "overload", "throttle")):
                    found.add("resource_pressure")
            if not found and not remote_symptom:
                found.add("application_failure")
            for fault in found:
                fault_support[fault].append(rec.evidence_id)
            log_signals.update(found)
    for fault in log_signals:
        fault_strength[fault] += log_weights[fault]
    # Only domain-specific typed log faults count as direct local evidence alongside DB/config/resource.
    domain_log_faults = log_signals & {
        "replication_failure", "settlement_delay", "distributed_txn_inconsistency",
        "payment_authorization_failure", "ledger_inconsistency", "reconciliation_mismatch",
        "duplicate_processing", "routing_instability", "dns_failure",
        "control_data_plane_inconsistency", "network_congestion", "packet_loss",
        "link_degradation", "intermittent_connectivity",
    }

    # These aggregate probe snapshots have no independent-event identity;
    # different receipt/source IDs and poll times may cover the same fault.
    # Keep every citation but cap each local modality/mechanism at its
    # strongest observation, just as for health, logs and change above.
    db_strength: dict[FaultClass, float] = {}
    for rec in by_kind.get("postgresql_observation", []):
        pinned = classify_pinned_local_measurement(rec)
        if pinned is not None:
            if pinned.status == "POSITIVE":
                degraded_ids.append(rec.evidence_id)
                fault_support["database_contention"].append(rec.evidence_id)
                db_strength["database_contention"] = max(
                    db_strength.get("database_contention", 0.0), pinned.strength,
                )
            elif pinned.status == "NEGATIVE":
                # No observed local lock wait is not an all-service health result.
                fault_counter["database_contention"].append(rec.evidence_id)
            continue
        p = rec.payload
        if p.get("reachable") is False:
            degraded_ids.append(rec.evidence_id)
            fault_support["dependency_unavailable"].append(rec.evidence_id)
            db_strength["dependency_unavailable"] = 5.0
        elif p.get("contended") is True or int(p.get("lock_waiting_queries", 0)) > 0 or int(p.get("ungranted_locks", 0)) > 0:
            degraded_ids.append(rec.evidence_id)
            fault_support["database_contention"].append(rec.evidence_id)
            wait_bonus = min(2.0, float(p.get("max_lock_wait_seconds", 0.0)) * 0.5)
            db_strength["database_contention"] = max(
                db_strength.get("database_contention", 0.0), 5.0 + wait_bonus,
            )
        elif p.get("reachable") is True and p.get("contended") is False:
            healthy_ids.append(rec.evidence_id)
            fault_counter["database_contention"].append(rec.evidence_id)
    for fault, strength in db_strength.items():
        fault_strength[fault] += strength
    direct_faults = set(db_strength)

    # Repeated collection of a single mechanism is not additional independent
    # fault evidence. Keep all audit citations but contribute at most its
    # strongest observed signal. Timing alone never reaches the attribution bar.
    config_strength = 0.0
    known_onset = onset_time if (onset_time is not None and onset_time.tzinfo is not None
                                 and onset_time.utcoffset() is not None and onset_time <= now) else None
    for rec in by_kind.get("deployment_config_change", []):
        pinned = classify_pinned_local_measurement(rec)
        if pinned is not None:
            if pinned.status == "POSITIVE":
                direct_faults.add("configuration_mismatch")
                degraded_ids.append(rec.evidence_id)
                fault_support["configuration_mismatch"].append(rec.evidence_id)
                config_strength = max(config_strength, pinned.strength)
            elif pinned.status == "NEGATIVE":
                fault_counter["configuration_mismatch"].append(rec.evidence_id)
            continue
        p = rec.payload
        if p.get("config_mismatch") is True:
            direct_faults.add("configuration_mismatch")
            degraded_ids.append(rec.evidence_id)
            fault_support["configuration_mismatch"].append(rec.evidence_id)
            config_strength = max(config_strength, 4.5)
        elif p.get("change_detected") is True and known_onset is not None:
            stamp = _parse_iso(p.get("changed_at"))
            if (stamp is not None and stamp <= rec.observed_at
                    and timedelta(0) < known_onset - stamp <= timedelta(minutes=15)):
                # Stable tie-break for two independent receipts with equal times;
                # invalid, future or stale payload times can never replace this.
                candidate = (stamp, rec.evidence_id)
                if change_witness is None or candidate > change_witness:
                    change_witness = candidate
                fault_support["configuration_mismatch"].append(rec.evidence_id)
                config_strength = max(config_strength, 1.5)
        elif p.get("config_mismatch") is False and p.get("change_detected") is False:
            fault_counter["configuration_mismatch"].append(rec.evidence_id)
    fault_strength["configuration_mismatch"] += config_strength

    resource_strength = 0.0
    for rec in by_kind.get("resource_queue_metrics", []):
        pinned = classify_pinned_local_measurement(rec)
        if pinned is not None:
            if pinned.status == "POSITIVE":
                direct_faults.add("resource_pressure")
                degraded_ids.append(rec.evidence_id)
                fault_support["resource_pressure"].append(rec.evidence_id)
                # Explicit terminal enqueue evidence tightens admission,
                # not authority or primary ranking. Preserve the incumbent
                # utilization-derived ordinal for an already saturated cell.
                measured_utils = [
                    float(rec.payload[k])
                    for k in ("cpu_utilization", "memory_utilization", "pool_utilization")
                    if isinstance(rec.payload.get(k), (int, float))
                ]
                util = max(measured_utils) if measured_utils else 0.85
                resource_strength = max(resource_strength, 4.0 + min(2.0, max(0.0, util - 0.8) * 5.0))
            elif pinned.status == "NEGATIVE":
                fault_counter["resource_pressure"].append(rec.evidence_id)
            continue
        p = rec.payload
        if p.get("saturated") is True:
            direct_faults.add("resource_pressure")
            degraded_ids.append(rec.evidence_id)
            fault_support["resource_pressure"].append(rec.evidence_id)
            measured_utils = [
                float(p[k])
                for k in ("cpu_utilization", "memory_utilization", "pool_utilization")
                if isinstance(p.get(k), (int, float))
            ]
            util = max(measured_utils) if measured_utils else 0.85
            resource_strength = max(resource_strength, 4.0 + min(2.0, max(0.0, util - 0.8) * 5.0))
        elif p.get("saturated") is False:
            fault_counter["resource_pressure"].append(rec.evidence_id)
    fault_strength["resource_pressure"] += resource_strength

    metric_strength: dict[FaultClass, float] = {}
    for rec in by_kind.get("timeseries_metrics", []):
        p = rec.payload
        shift = p.get("max_shift_score", 0.0)
        if (p.get("anomalous") is not True or not _finite_observed_number(shift) or shift < 2.5):
            continue
        offset = p.get("earliest_onset_offset")
        if (
            (_finite_observed_number(offset) and offset >= 0)
            and (earliest_onset_offset is None or offset < earliest_onset_offset)
        ):
            earliest_onset_offset = float(offset)
        degraded_ids.append(rec.evidence_id)
        # The collector includes healthy indicators as well as anomalous ones.
        # Only an indicator's own score can support a specific mechanism.
        scores = p.get("indicator_scores")
        mechanisms: dict[FaultClass, float] = {}
        for indicator, detail in scores.items() if isinstance(scores, dict) else ():
            value = detail.get("score") if isinstance(detail, dict) else None
            if (not isinstance(indicator, str) or not _finite_observed_number(value) or value < 2.5):
                continue
            name = indicator.lower()
            if any(token in name for token in ("packet_loss", "pkt_loss", "loss_ratio", "drop_rate")):
                cause = "packet_loss"
            elif any(token in name for token in ("link_deg", "jitter", "rtt_spike", "bandwidth_drop", "crc_error")):
                cause = "link_degradation"
            elif any(token in name for token in ("congestion", "buffer_full", "ecn_mark", "queue_drop")):
                cause = "network_congestion"
            elif any(token in name for token in ("intermittent", "reachability_loss")):
                cause = "intermittent_connectivity"
            elif any(token in name for token in ("route_flap", "bgp", "prefix_withdraw")):
                cause = "routing_instability"
            elif any(token in name for token in ("dns_err", "servfail")):
                cause = "dns_failure"
            elif any(token in name for token in ("repl", "wal_lag")):
                cause = "replication_failure"
            elif "settlement" in name:
                cause = "settlement_delay"
            elif any(token in name for token in ("cpu", "mem", "queue", "pool")):
                cause = "resource_pressure"
            elif any(token in name for token in ("lock", "db", "query")):
                cause = "database_contention"
            else:
                continue
            mechanisms[cause] = max(mechanisms.get(cause, 0.0), min(value, shift))
        if mechanisms:
            for cause, value in mechanisms.items():
                fault_support[cause].append(rec.evidence_id)
                _dom_metric_faults = {
                    "packet_loss", "link_degradation", "network_congestion", "intermittent_connectivity",
                    "routing_instability", "dns_failure", "replication_failure", "settlement_delay",
                }
                boost = 4.0 if cause in _dom_metric_faults else min(3.5, value * 0.4)
                metric_strength[cause] = max(metric_strength.get(cause, 0.0), boost)
                if cause in _dom_metric_faults:
                    direct_faults.add(cause)
        else:
            # Unexplained degradation cannot justify a typed recovery.
            fault_support["application_failure"].append(rec.evidence_id)
            metric_strength["application_failure"] = max(
                metric_strength.get("application_failure", 0.0), min(2.5, shift * 0.3),
            )
    for fault, strength in metric_strength.items():
        fault_strength[fault] += strength

    direct_faults.update(domain_log_faults)
    # An HTTP error, an uncategorized log and latency can all describe the
    # same failed request. Against an uncontradicted direct local measurement,
    # retain their citations but count only the strongest generic symptom.
    # A change timestamp, category name or anomalous series alone cannot do this.
    if direct_faults and not any(fault_counter[fault] for fault in direct_faults):
        fault_strength["application_failure"] = max(
            generic_health,
            log_weights["application_failure"] if "application_failure" in log_signals else 0.0,
            metric_strength.get("application_failure", 0.0),
        )

    return {
        "service": service,
        "by_kind": by_kind,
        "fault_support": fault_support,
        "fault_counter": fault_counter,
        "fault_strength": fault_strength,
        "direct_faults": direct_faults,
        "healthy_ids": healthy_ids,
        "current_healthy": latest_http_health is not None and not ambiguous_health,
        "current_health_observed_at": (
            max(r.observed_at for r in current_health) if current_health else None
        ),
        "ambiguous_health_ids": sorted({evidence_id for observed_at, evidence_id in ambiguous_health
                                        if latest_http_health is None or observed_at >= latest_http_health}),
        "superseded_health_ids": superseded_health,
        "degraded_ids": degraded_ids,
        "earliest_onset_offset": earliest_onset_offset,
        "change_witness": change_witness,
    }


@dataclass(frozen=True)
class SampledChange:
    domain: str
    start: datetime
    end: datetime
    prior: datetime
    run_start: datetime
    run_end: datetime
    evidence_ids: tuple[str, ...]


def _sampled_change(records: Sequence[OperationalEvidenceRecord]) -> SampledChange | None:
    """Require consistent clock-bound windows for all qualifying metric snapshots.

    This binds a retrospective run selected using the whole observed block,
    not the time the detector could warn or the onset of a physical failure. A digest binds the stated clock, not its authenticity.
    """
    found: list[SampledChange] = []
    for r in records:
        p = r.payload
        score = p.get("max_shift_score")
        if r.source_kind != "timeseries_metrics" or p.get("anomalous") is not True:
            continue
        if not _finite_observed_number(score) or score < 2.5:
            return None
        w = p.get("sampled_change_window")
        if not isinstance(w, dict) or p.get("out_of_range_indicator_count"):
            return None
        domain = w.get("clock_domain")
        offset, count = w.get("offset_steps"), w.get("sample_count")
        if (not isinstance(domain, str) or not 1 <= len(domain) <= 80 or domain != domain.strip()
                or not domain.isprintable() or type(offset) is not int or type(count) is not int
                or type(p.get("earliest_onset_offset")) is not int
                or offset != p["earliest_onset_offset"] or not 1 <= offset < count <= 10000):
            return None
        indicators = p.get("indicator_scores")
        if not isinstance(indicators, dict):
            return None
        positions = [
            item["onset_offset_steps"] for item in indicators.values()
            if (isinstance(item, dict) and type(item.get("score")) in (int, float)
                and _finite_observed_number(item["score"])
                and 2.5 <= item["score"] <= score and type(item.get("onset_offset_steps")) is int)
        ]
        if not positions or min(positions) != offset:
            return None
        interval, persistence = w.get("sample_interval_microseconds"), w.get("persistence_samples")
        if (type(interval) is not int or not 0 < interval <= 86_400_000_000
                or type(persistence) is not int or persistence != min(5, count)
                or offset + persistence > count):
            return None
        start, end, prior, run_start, run_end = (
            _parse_iso(w.get(k)) for k in ("window_start", "window_end", "prior_sample",
                                          "retrospective_run_start_sample", "run_end_sample")
        )
        step = timedelta(microseconds=interval)
        if (any(t is None for t in (start, end, prior, run_start, run_end))
                or not start <= prior < run_start <= run_end <= end <= r.observed_at
                or prior-start != step*(offset-1) or run_start-start != step*offset
                or run_end-start != step*(offset+persistence-1) or end-start != step*(count-1)):
            return None
        found.append(SampledChange(domain, start, end, prior, run_start, run_end, (r.evidence_id,)))
    if not found:
        return None
    first = found[0]
    identity = (first.domain, first.start, first.end, first.prior, first.run_start, first.run_end)
    if any((w.domain, w.start, w.end, w.prior, w.run_start, w.run_end) != identity for w in found):
        return None
    return SampledChange(*identity, tuple(sorted({eid for w in found for eid in w.evidence_ids})))


def _measured_precedence(caller: SampledChange | None, dep: SampledChange | None) -> str:
    """Order two retrospectively chosen run-start intervals only on a shared declared clock.

    The observed windows must cover both detections. Leave a two-second
    deadband in actual UTC time, not in a number of samples.
    """
    if (caller is None or dep is None or caller.domain != dep.domain
            or max(caller.start, dep.start) > min(caller.prior, dep.prior)
            or min(caller.end, dep.end) < max(caller.run_end, dep.run_end)):
        return "unknown"
    if caller.prior - dep.run_start > timedelta(seconds=2):
        return "dependency_earlier"
    if dep.prior - caller.run_start > timedelta(seconds=2):
        return "caller_earlier"
    return "unknown"


def _is_request_trace(record: OperationalEvidenceRecord) -> bool:
    return record.source_kind == "distributed_traces" and isinstance(record.payload, dict) and "spans" in record.payload


def _trace_text(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
        and value.isprintable() and not _is_injection_text(value)
    )


def _trace_id_list(value: object) -> bool:
    return (
        isinstance(value, list) and len(value) <= 64 and all(_trace_text(v) for v in value)
        and len(set(value)) == len(value)
    )


def _parse_request_trace(record: OperationalEvidenceRecord) -> dict[str, dict[str, Any]] | None:
    """Validate one bounded request graph. The caller is a named collector, not an oracle."""
    spans = record.payload.get("spans")
    if not isinstance(spans, list) or not 1 <= len(spans) <= 64:
        return None
    parsed: dict[str, dict[str, Any]] = {}
    trace_ids = set()
    required = {
        "trace_id", "span_id", "parent_span_id", "service", "started_ns", "ended_ns",
        "status_code", "outcome", "child_span_ids", "failed_dependency_span_ids", "contract_violations",
    }
    for span in spans:
        if not isinstance(span, dict) or not required <= span.keys() <= (required | {"budget_ms"}):
            return None
        identifier, parent, trace = (span.get(k) for k in ("span_id", "parent_span_id", "trace_id"))
        start, end, code, violations = (span.get(k) for k in ("started_ns", "ended_ns", "status_code", "contract_violations"))
        outcome, children, failed = (span.get(k) for k in ("outcome", "child_span_ids", "failed_dependency_span_ids"))
        budget = span.get("budget_ms")
        if (not all(_trace_text(v) for v in (identifier, trace, span.get("service")))
                or "parent_span_id" not in span or (parent is not None and not _trace_text(parent))
                or identifier in parsed or identifier == parent
                or type(start) is not int or type(end) is not int or not 0 <= start <= end < 2**63
                or type(code) is not int or not 100 <= code <= 599
                or type(violations) is not int or not 0 <= violations < 2**63
                or not isinstance(outcome, str)
                or outcome not in {"success", "local_exception", "dependency_rejection", "other_failure"}
                or not _trace_id_list(children) or not _trace_id_list(failed)
                or identifier in children or not set(failed).issubset(children)
                or (outcome == "success" and not 200 <= code < 400)
                or (outcome != "success" and code < 400)
                or (outcome in {"local_exception", "dependency_rejection"} and code < 500)
                or (outcome == "dependency_rejection" and not failed)
                or (budget is not None and (not _finite_observed_number(budget) or not 0 < budget <= 86_400_000))):
            return None
        trace_ids.add(trace)
        parsed[identifier] = span
    roots = [s for s in parsed.values() if s["parent_span_id"] is None]
    if len(trace_ids) != 1 or len(roots) != 1 or roots[0]["service"] != record.target_service:
        return None
    return parsed


def _union_duration_ns(spans: Sequence[dict[str, Any]]) -> int:
    """Count simultaneous child waits once, not once per parallel attempt."""
    intervals = sorted((s["started_ns"], s["ended_ns"]) for s in spans)
    total = end = 0
    for start, stop in intervals:
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def _evaluate_request_trace(
    parsed: dict[str, dict[str, Any]], evidence_ids: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Replay request observations; do not turn trace ancestry into causal exclusivity."""
    origins: list[dict[str, Any]] = []
    propagation: list[dict[str, Any]] = []
    gaps: set[str] = set()
    trace = next(iter(parsed.values()))["trace_id"]
    # A finite parent forest must be a tree rooted at the named request. Validate
    # both sides of every edge, including attempted calls that later succeeded.
    for ident, s in parsed.items():
        parent_id = s["parent_span_id"]
        if parent_id is not None:
            parent = parsed.get(parent_id)
            if parent is None:
                gaps.add("MISSING_PARENT")
            elif (ident not in parent["child_span_ids"]
                  or not parent["started_ns"] <= s["started_ns"] <= s["ended_ns"] <= parent["ended_ns"]):
                gaps.add("INCONSISTENT_PARENT_BINDING")
        for child_id in s["child_span_ids"]:
            child = parsed.get(child_id)
            if child is None:
                gaps.add("MISSING_CHILD")
            elif child["parent_span_id"] != ident:
                gaps.add("INCONSISTENT_CHILD_BINDING")
        if any(cid in parsed and parsed[cid]["status_code"] < 400 for cid in s["failed_dependency_span_ids"]):
            gaps.add("CONFLICTING_DEPENDENCY_RESULT")
        if parent_id is not None:
            visited = {ident}
            while parent_id is not None and parent_id in parsed:
                if parent_id in visited:
                    gaps.add("CYCLIC_SPAN_LINEAGE")
                    break
                visited.add(parent_id)
                parent_id = parsed[parent_id]["parent_span_id"]
    # Broken identity, temporal or result constraints invalidate the purported
    # path altogether. Missing observations retain genuine local event facts.
    if gaps - {"MISSING_PARENT", "MISSING_CHILD"}:
        return [], [], sorted(gaps)

    structure_complete = not gaps
    for ident, s in parsed.items():
        item = {"trace_id": trace, "span_id": ident, "service": s["service"],
                "supporting_evidence_ids": evidence_ids}
        if s["outcome"] == "local_exception":
            # This records an exception site, not independence of causes.
            # Failed children may be handled or may have contributed to the
            # exception. Never resolve that question from exception location.
            failed_child_observed = any(
                cid in parsed and parsed[cid]["status_code"] >= 400 for cid in s["child_span_ids"]
            )
            origins.append({**item, "mechanism": "observed_local_exception",
                            "independence_from_dependency_errors": "NOT_ESTABLISHED",
                            "failed_child_observed": failed_child_observed})
        if s["contract_violations"]:
            origins.append({**item, "mechanism": "observed_local_contract_violation",
                            "contract_scope": "operation_given_observed_inputs",
                            "violations": s["contract_violations"]})
        # When the child roster is incomplete, unobserved child activity
        # cannot be counted as local elapsed time.
        if structure_complete and s.get("budget_ms") is not None:
            duration = s["ended_ns"] - s["started_ns"] - _union_duration_ns(
                [parsed[child] for child in s["child_span_ids"]]
            )
            if duration > s["budget_ms"] * 1_000_000:
                origins.append({**item, "mechanism": "local_elapsed_budget_exceeded",
                                "local_elapsed_ns": duration, "local_budget_ms": s["budget_ms"],
                                "duration_scope": "elapsed_outside_observed_child_spans_not_cpu_or_unique_cause"})
        if s["outcome"] == "other_failure":
            gaps.add("UNEXPLAINED_FAILED_OPERATION")
        if s["outcome"] == "dependency_rejection":
            for child_id in s["failed_dependency_span_ids"]:
                if child_id in parsed:
                    propagation.append({**item, "failed_child_span_id": child_id,
                                        "failed_child_service": parsed[child_id]["service"]})
    return origins, propagation, sorted(gaps)


def infer_request_origins(
    admitted: Sequence[OperationalEvidenceRecord],
    original: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """Observed-request initiators, not intervention proof or incident completeness.

    The collector must record actual local exceptions, independent local
    contract checks, all observed outbound attempts and an explicitly local
    elapsed-time budget. In particular, an enclosing success does not erase
    a genuine handled/retried child failure. Structural integrity plus a
    checksum cannot independently authenticate a caller's observation.
    """
    admission = {id(r) for r in admitted}
    groups: dict[str, list[tuple[OperationalEvidenceRecord, dict[str, dict[str, Any]]]]] = {}
    rejected: list[str] = []
    quarantined_traces: set[str] = set()

    def reject(record: OperationalEvidenceRecord) -> None:
        rejected.append(record.evidence_id if _trace_text(record.evidence_id) else "INVALID_EVIDENCE_ID")
        raw = record.payload.get("spans")
        if isinstance(raw, list) and len(raw) <= 64:
            quarantined_traces.update(
                span["trace_id"] for span in raw if isinstance(span, dict) and _trace_text(span.get("trace_id"))
            )

    for record in original:
        if not _is_request_trace(record):
            continue
        if id(record) not in admission or record.observed_at > now or record.ingested_at > now:
            reject(record)
            continue
        parsed = _parse_request_trace(record)
        if parsed is None:
            reject(record)
            continue
        trace = next(iter(parsed.values()))["trace_id"]
        groups.setdefault(trace, []).append((record, parsed))
    if not groups and not rejected:
        return None
    origins, propagation, unresolved = [], [], []
    completed = 0
    for trace, copies in sorted(groups.items()):
        record, parsed = copies[0]
        if trace in quarantined_traces or any(
            other != parsed or r.target_version != record.target_version for r, other in copies
        ):
            unresolved.append({"trace_id": trace, "reasons": ["CONFLICTING_REQUEST_OBSERVATIONS"]})
            rejected.extend(r.evidence_id for r, _ in copies)
            continue
        local, links, gaps = _evaluate_request_trace(parsed, sorted({r.evidence_id for r, _ in copies}))
        origins.extend(local)
        propagation.extend(links)
        if gaps:
            unresolved.append({"trace_id": trace, "reasons": gaps})
        else:
            completed += 1
    origins.sort(key=lambda r: (r["trace_id"], r["span_id"], r["mechanism"]))
    propagation.sort(key=lambda r: (r["trace_id"], r["span_id"], r["failed_child_span_id"]))
    return {
        "scope": "observed_request_operations_assuming_collector_fidelity",
        "status": "COMPLETE_CAPTURE" if not rejected and not unresolved else "INCOMPLETE_CAPTURE",
        "request_count": len(groups), "completed_requests": completed,
        # "Origin" denotes captured event sites only, including handled errors.
        # It is not an exclusive causal root set or proof of incident impact.
        "origin_services": sorted({r["service"] for r in origins}),
        "root_set_status": "NOT_ESTABLISHED",
        "local_events": origins, "dependency_rejections": propagation,
        "unresolved_requests": unresolved, "rejected_evidence_ids": sorted(set(rejected)),
        "causal_certificate": None, "auto_execute": False,
    }


def _direct_point_polarity(record: OperationalEvidenceRecord) -> str | None:
    """Coherent own-mechanism point status, with quantitative positive admission."""
    p = record.payload
    pinned = classify_pinned_local_measurement(record)
    if pinned is not None:
        return pinned.status.lower() if pinned.status in {"POSITIVE", "NEGATIVE"} else None
    if record.source_kind == "resource_queue_metrics":
        observed = p.get("saturated")
        if observed is False:
            return "negative"
        if observed is True:
            wait, depth = p.get("queue_wait_ms"), p.get("queue_depth")
            util = [p[k] for k in ("cpu_utilization", "memory_utilization", "pool_utilization")
                    if p.get(k) is not None]
            if (_finite_observed_number(wait) and wait > 0
                    and (depth is None or type(depth) is int and depth >= 0)
                    and all(_finite_observed_number(v) and 0 <= v <= 1 for v in util)
                    and (wait >= 2000 or depth is not None and depth >= 50 or any(v >= .85 for v in util))):
                return "positive"
    elif record.source_kind == "deployment_config_change":
        # Merely reporting that a version changed does not establish the
        # desired version. Require explicit desired/observed comparison
        # rather than supersede an older clear with an aggregate assertion.
        if classify_explicit_legacy_config_point(record) == "positive":
            return "positive"
        if p.get("config_mismatch") is False and p.get("change_detected") is False:
            return "negative"
    elif record.source_kind == "postgresql_observation" and p.get("reachable") is True:
        observed = p.get("contended")
        counts = [p.get(k, 0) for k in ("lock_waiting_queries", "ungranted_locks")]
        if (observed is not None and type(observed) is not bool
                or any(type(n) is not int or n < 0 for n in counts)
                or observed is False and any(counts)):
            return None
        if any(counts):
            return "positive"
        if observed is False:
            return "negative"
    return None


def _quantified_direct_clear(record: OperationalEvidenceRecord) -> bool:
    """A measured clear is narrower than an aggregate healthy flag."""
    pinned = classify_pinned_local_measurement(record)
    if pinned is not None:
        return pinned.status == "NEGATIVE"
    p = record.payload
    if record.source_kind == "postgresql_observation":
        counts = [p.get(k) for k in ("lock_waiting_queries", "ungranted_locks")]
        wait = p.get("max_lock_wait_seconds", 0)
        return (
            p.get("reachable") is True and p.get("contended") is False
            and all(type(v) is int and v == 0 for v in counts)
            and _finite_observed_number(wait) and wait == 0
        )
    if record.source_kind == "deployment_config_change":
        return classify_explicit_legacy_config_point(record) == "negative"
    # A legacy saturation flag does not prove a successful bounded admission.
    return False


def _transition_profile(record: OperationalEvidenceRecord) -> tuple[Any, ...]:
    """Do not compare states across a changed measurement specification."""
    p = record.payload
    if record.source_kind == "resource_queue_metrics":
        pinned = classify_pinned_local_measurement(record)
        return ("bounded_queue", p.get("queue_capacity")) if pinned is not None else ("legacy_queue",)
    if record.source_kind == "postgresql_observation":
        return ("database", p.get("stats_scope"), p.get("database_name"))
    if classify_pinned_local_measurement(record) is not None:
        return ("loaded_revision", p.get("configuration_measurement_scope"), p.get("expected_loaded_revision"))
    return ("configuration", p.get("expected_version"))


def _earlier_direct_epochs(
    classified: Sequence[tuple[OperationalEvidenceRecord, AdmissionState]],
    admitted: Sequence[OperationalEvidenceRecord],
    now: datetime,
) -> tuple[set[int], list[dict[str, Any]]]:
    """Keep current point evidence distinct from earlier measured episodes.

    A newer explicit positive head may supersede an earlier clear. A strictly
    newer *quantified* clear of the exact same measurement scope makes the
    earlier positive historical, not proof of sustained recovery. Invalid,
    missing or contradictory heads cannot establish either transition.
    """
    groups: dict[tuple[str, ...], list[tuple[OperationalEvidenceRecord, str | None]]] = {}
    blocked_streams: set[tuple[str, ...]] = set()
    admitted_ids = {id(rec) for rec in admitted}
    direct_kinds = {"resource_queue_metrics", "postgresql_observation", "deployment_config_change"}
    for rec, state in classified:
        # Invalid envelopes can still identify their purported stream.
        # Never advance that stream on the basis of a different valid head.
        identity = (rec.target_service, rec.source_kind, rec.source_id, rec.source_version)
        if (not all(isinstance(v, str) for v in identity) or rec.source_kind not in direct_kinds
                or rec.target_version is not None and not isinstance(rec.target_version, str)):
            continue
        key = (*identity, rec.target_version or "")
        if state in {"INVALID_ENVELOPE", "CORRUPTED"}:
            blocked_streams.add(key)
            continue
        if state not in {"FRESH", "MISSING", "UNAVAILABLE", "STALE"}:
            continue
        if not rec.observed_at <= rec.ingested_at <= now:
            blocked_streams.add(key)
            continue
        polarity = _direct_point_polarity(rec) if id(rec) in admitted_ids else None
        groups.setdefault(key, []).append((rec, polarity))

    superseded: set[int] = set()
    transitions: list[dict[str, Any]] = []
    for key, rows in sorted(groups.items()):
        if key in blocked_streams:
            continue
        latest = max(rec.observed_at for rec, _ in rows)
        heads = [rec for rec, _ in rows if rec.observed_at == latest]
        head_states = {polarity for rec, polarity in rows if rec.observed_at == latest}
        if len(head_states) != 1 or None in head_states:
            continue
        newest_ingestion = max(rec.ingested_at for rec in heads)
        pinned_stream = any(
            id(rec) in admitted_ids and (classify_pinned_local_measurement(rec) is not None
                                         or classify_explicit_legacy_config_point(rec) is not None)
            for rec, _ in rows
        )
        if any(polarity is None and (
            rec.ingested_at > newest_ingestion or pinned_stream and rec.ingested_at == newest_ingestion
        ) for rec, polarity in rows):
            continue
        state = next(iter(head_states))
        if state == "positive":
            earlier_clear = [rec.observed_at for rec, polarity in rows
                             if polarity == "negative" and rec.observed_at < latest]
            if earlier_clear:
                boundary = max(earlier_clear)
                superseded.update(id(rec) for rec, polarity in rows
                                  if polarity in {"positive", "negative"} and rec.observed_at <= boundary)
            continue
        # A positive-to-clear transition requires actual local quantitative
        # absence/observed admission, not merely the collector's boolean.
        if not all(_quantified_direct_clear(rec) for rec in heads):
            continue
        profiles = [_transition_profile(rec) for rec in heads]
        if any(profile != profiles[0] for profile in profiles[1:]):
            continue
        previous = [rec for rec, polarity in rows if polarity == "positive" and rec.observed_at < latest]
        if not previous or any(_transition_profile(rec) != profiles[0] for rec in previous):
            continue
        superseded.update(id(rec) for rec in previous)
        transitions.append({
            "service": key[0],
            "source_kind": key[1],
            "source_id": key[2],
            "previous_positive_evidence_ids": sorted({rec.evidence_id for rec in previous}),
            "current_clear_evidence_ids": sorted({rec.evidence_id for rec in heads}),
            "latest_positive_observed_at": max(rec.observed_at for rec in previous).isoformat(),
            "current_clear_observed_at": latest.isoformat(),
            "scope": "observed_point_transition_not_stable_incident_recovery",
        })
    return superseded, transitions



def _unresolved_pinned_direct_heads(
    classified: Sequence[tuple[OperationalEvidenceRecord, AdmissionState]],
    admitted: Sequence[OperationalEvidenceRecord],
    superseded: set[int],
    now: datetime,
) -> tuple[set[int], list[dict[str, Any]]]:
    """Prevent historical scoped positives from authorizing a current action.

    A failed later collection is not a negative measurement. Compare only
    observations attributed to the same collector and named target. Keep
    actual earlier fault receipts for audit, but exclude their mechanisms
    from current root scoring when an admitted comparable head is absent.
    """
    admitted_ids = {id(rec) for rec in admitted}
    groups: dict[tuple[str, str, str], list[tuple[OperationalEvidenceRecord, AdmissionState]]] = {}
    for rec, state in classified:
        if (not all(isinstance(v, str) for v in (rec.target_service, rec.source_kind, rec.source_id))
                or rec.source_kind not in {"resource_queue_metrics", "postgresql_observation", "deployment_config_change"}):
            continue
        groups.setdefault((rec.target_service, rec.source_kind, rec.source_id), []).append((rec, state))

    def current_clock(rec: OperationalEvidenceRecord) -> bool:
        try:
            return rec.observed_at <= rec.ingested_at <= now
        except (TypeError, ValueError, OverflowError):
            return False

    def measured_polarity(rec: OperationalEvidenceRecord) -> str | None:
        typed = classify_pinned_local_measurement(rec)
        if typed is not None:
            return typed.status.lower() if typed.status in {"POSITIVE", "NEGATIVE"} else None
        return classify_explicit_legacy_config_point(rec)

    excluded: set[int] = set()
    unresolved: list[dict[str, Any]] = []
    for key, rows in sorted(groups.items()):
        # Explicit structured positive (or actual bounded named legacy
        # revision comparison) is the precondition. A digest-valid stale
        # positive is historical evidence of a coverage obligation, not a
        # current fault vote. Solely legacy aggregate cues are unchanged.
        candidates = [
            rec for rec, state in rows
            if id(rec) not in superseded
            and (id(rec) in admitted_ids or (state == "STALE" and current_clock(rec)))
            and measured_polarity(rec) == "positive"
        ]
        if not candidates:
            continue

        comparable: list[tuple[OperationalEvidenceRecord, str]] = []
        unknown: list[OperationalEvidenceRecord] = []
        for rec, _ in rows:
            if id(rec) in superseded:
                continue
            polarity = measured_polarity(rec) if id(rec) in admitted_ids else None
            if current_clock(rec) and polarity is not None:
                comparable.append((rec, polarity))
            else:
                unknown.append(rec)

        # Both clocks matter: a newly ingested stale cached value or
        # unavailable poll can invalidate an older captured positive even
        # when the payload's observed clock has not advanced.
        if comparable:
            latest_obs = max(rec.observed_at for rec, _ in comparable)
            heads = [(rec, status) for rec, status in comparable if rec.observed_at == latest_obs]
            latest_ingested = max(rec.ingested_at for rec, _ in heads)
            blockers = [
                rec for rec in unknown
                if not current_clock(rec) or rec.observed_at >= latest_obs or rec.ingested_at >= latest_ingested
            ]
        else:
            heads, blockers = [], unknown

        def profile(rec: OperationalEvidenceRecord) -> tuple[Any, ...]:
            return rec.source_version, rec.target_version, _transition_profile(rec)

        compatible_heads = bool(heads) and all(
            status == heads[0][1] and profile(rec) == profile(heads[0][0])
            for rec, status in heads
        )
        changed_profile = bool(heads) and any(profile(rec) != profile(heads[0][0]) for rec in candidates)
        # The earlier-epoch logic already handles a strict quantified clear.
        # Any remaining positive alongside a comparable negative head is
        # unresolved, not silently converted to a negative or healthy point.
        opposing_head = bool(heads) and heads[0][1] != "positive"
        if not blockers and compatible_heads and not changed_profile and not opposing_head:
            continue

        # A uniquely current, valid positive can still establish a local
        # observation under a *new* profile. Its predecessor is incomparable.
        # Unknown or conflicting current heads cannot support either state.
        keep = ({id(rec) for rec, _ in heads}
                if not blockers and compatible_heads and not opposing_head else set())
        withheld = [rec for rec, _ in rows if id(rec) in admitted_ids and id(rec) not in keep]
        # A stale-only historical positive requires an incomplete scope
        # even when there are no admitted rows to exclude from scoring.
        if not withheld and not any(id(rec) not in admitted_ids for rec in candidates):
            continue
        excluded.update(id(rec) for rec in withheld)
        head_refs = sorted({rec.evidence_id for rec, _ in heads} | {rec.evidence_id for rec in blockers})
        reasons = []
        if blockers:
            reasons.append("UNAVAILABLE_OR_UNADMITTED_CURRENT_HEAD")
        if not compatible_heads:
            reasons.append("INCOMPATIBLE_CURRENT_HEADS")
        if changed_profile:
            reasons.append("MEASUREMENT_PROFILE_CHANGED")
        if opposing_head:
            reasons.append("UNRESOLVED_OPPOSING_CURRENT_POINT")
        unresolved.append({
            "service": key[0], "source_kind": key[1], "source_id": key[2],
            "historical_positive_evidence_ids": sorted({rec.evidence_id for rec in candidates if id(rec) not in keep}),
            "withheld_evidence_ids": sorted({rec.evidence_id for rec in withheld}),
            "current_head_evidence_ids": head_refs,
            "reasons": reasons,
            "scope": "current_mechanism_unresolved_not_observed_recovery",
        })
    return excluded, unresolved


def _observed_dependency_only_callers(
    admitted: Sequence[OperationalEvidenceRecord],
    original: Sequence[OperationalEvidenceRecord],
    request_origins: dict[str, Any] | None,
    *,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """Cross-bind observed caller rejections, never infer an unseen child's cause.

    A generic 503 is not a separate local root when the *observed* failed
    invocations all explicitly rejected an actual outbound result. Require
    both the current local execution roster and request trace identities,
    with no independent local error evidence. Incomplete child telemetry
    may explain a caller's uncertainty, never localize that hidden child.
    """
    if request_origins is None:
        return {}
    from backend.investigator.direct_fault_evidence import _current_streams, _current_trials

    rejected = set(request_origins["rejected_evidence_ids"])
    permitted_gaps = {"MISSING_CHILD", "MISSING_PARENT", "UNEXPLAINED_FAILED_OPERATION"}
    invalid_traces = {
        row["trace_id"] for row in request_origins["unresolved_requests"]
        if set(row["reasons"]) - permitted_gaps
    }
    traces: dict[str, tuple[dict[str, dict[str, Any]], set[str]]] = {}
    sites: dict[tuple[str, str], set[str]] = {}
    for rec in admitted:
        if not _is_request_trace(rec) or rec.evidence_id in rejected or not rec.observed_at <= rec.ingested_at <= now:
            continue
        parsed = _parse_request_trace(rec)
        if not parsed:
            continue
        trace_id = next(iter(parsed.values()))["trace_id"]
        if trace_id in invalid_traces:
            continue
        if trace_id not in traces:
            traces[trace_id] = parsed, set()
        traces[trace_id][1].add(rec.evidence_id)
        for span_id, span in parsed.items():
            sites.setdefault((span["service"], span_id), set()).add(trace_id)

    trials = _current_trials(admitted, original, now)
    streams: dict[str, list[tuple[OperationalEvidenceRecord, set[str]]]] = {}
    for svc, row, refs in _current_streams(admitted, original, now):
        if "execution_observations" in row.payload:
            streams.setdefault(svc, []).append((row, refs))
    # Only explicit dependency-category logs are admitted to this bounded
    # diagnostic correction. Generic local errors (even in one fresh source)
    # leave the independent-local explanation open.
    remote_categories = {
        "upstream", "downstream", "upstream_error", "downstream_error",
        "dependency_failure", "dependency_rejection", "dep_unavailable",
        "dependency_unavailable", "connect_refused", "connection_refused",
    }
    log_by_service: dict[str, list[OperationalEvidenceRecord]] = {}
    for row in admitted:
        if row.source_kind == "application_logs":
            log_by_service.setdefault(row.target_service, []).append(row)

    source_keys: dict[str, set[tuple[str, str]]] = {}
    for other in original:
        if (isinstance(other, OperationalEvidenceRecord) and isinstance(other.target_service, str)
                and isinstance(other.source_kind, str) and isinstance(other.source_id, str)
                and isinstance(other.payload, dict) and "execution_observations" in other.payload):
            source_keys.setdefault(other.target_service, set()).add((other.source_kind, other.source_id))
    receipt_times = {r.evidence_id: r.observed_at for r in admitted if _is_request_trace(r)}
    result = {}
    for svc, current in sorted(streams.items()):
        # A single coherent measured execution roster is currently supported;
        # an omitted, stale, duplicate or conflicting second execution stream
        # cannot be silently declared absent.
        if len(current) != 1:
            continue
        row, refs = current[0]
        if source_keys.get(svc, set()) != {(row.source_kind, row.source_id)}:
            continue
        raw = row.payload["execution_observations"]
        if not isinstance(raw, list) or not raw:
            continue
        expected = {
            e.get("trial_id") for e in raw if isinstance(e, dict) and isinstance(e.get("trial_id"), str)
        }
        if len(expected) != len(raw) or len(expected) != row.payload.get("attempted_sample_count"):
            continue
        local = {tid: trials[(svc, tid)][0] for tid in expected if (svc, tid) in trials}
        if set(local) != expected or any(
            t.arithmetic_violation or t.sample is not None and not t.sample.matches
            or t.execution.outcome not in {"RETURNED", "DEPENDENCY_FAILURE"}
            for t in local.values()
        ):
            continue
        failed = {tid: t for tid, t in local.items() if t.execution.outcome == "DEPENDENCY_FAILURE"}
        if not failed:
            continue
        logs = log_by_service.get(svc, [])
        log_refs = set()
        valid_logs = bool(logs)
        for log in logs:
            payload = log.payload
            count, cats = payload.get("error_count"), payload.get("error_categories")
            if (type(count) is not int or count < 0 or payload.get("truncated") is True
                    or not isinstance(cats, dict)
                    or any(not isinstance(k, str) or k.lower() not in remote_categories
                           or type(v) is not int or v < 0 for k, v in cats.items())
                    or sum(cats.values()) != count):
                valid_logs = False
                break
            if count:
                if log.observed_at != row.observed_at:
                    # No common observation window was established. A
                    # later generic failure might be a separate incident.
                    valid_logs = False
                    break
                log_refs.add(log.evidence_id)
        if not valid_logs or not log_refs:
            continue

        proof_refs = set(refs) | log_refs
        children, missing_children = set(), set()
        all_bound = True
        for tid, trial in sorted(failed.items()):
            trace_ids = sites.get((svc, tid), set())
            if len(trace_ids) != 1:
                all_bound = False
                break
            trace_id = next(iter(trace_ids))
            spans, span_refs = traces[trace_id]
            span_refs = {ref for ref in span_refs if receipt_times.get(ref) == row.observed_at}
            if not span_refs:
                all_bound = False
                break
            caller = spans[tid]
            observed = {sid: (child, status)
                        for _, child, attempts in trial.execution.groups for sid, status in attempts}
            final_failed = {attempts[-1][0] for _, _, attempts in trial.execution.groups
                            if attempts[-1][1] == "FAILED"}
            cited = set(caller["failed_dependency_span_ids"])
            if (caller["outcome"] != "dependency_rejection"
                    or set(observed) != set(caller["child_span_ids"])
                    or not cited or not cited <= final_failed
                    or any(observed[child_id][0] == svc for child_id in cited)):
                all_bound = False
                break
            for child_id, (child_service, child_status) in observed.items():
                child = spans.get(child_id)
                if child is not None and (
                    child["service"] != child_service
                    or (child["status_code"] >= 400) != (child_status == "FAILED")
                ):
                    all_bound = False
                    break
                if child_id in cited:
                    children.add(child_service)
                    if child is None:
                        missing_children.add(child_service)
            if not all_bound:
                break
            proof_refs.update(span_refs)
            proof_refs.update(trials[(svc, tid)][1])
        if all_bound:
            result[svc] = {
                "affected_caller": svc, "observed_at": row.observed_at.isoformat(),
                "observed_failed_dependencies": sorted(children),
                "dependencies_missing_child_observation": sorted(missing_children),
                "observed_rejected_trials": sorted(failed),
                "supporting_evidence_ids": sorted(proof_refs),
                "scope": "observed_dependency_result_rejection_not_complete_incident_cause",
            }
    return result


def analyze_operational_evidence(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime | None = None,
    onset_time: datetime | None = None,
    calibrator: Callable[[float], float] | None = None,
    runtime_diagnostics_service: str | None = None,
    require_measured_dependency_order: bool = False,
    detect_latent_confounders: bool = False,
    include_compositional_findings: bool = False,
) -> InvestigationReport:
    """Investigate evidence, optionally requiring comparable sampled clocks for ancestry.

    The opt-in mode has no production selection path. It declines directional
    attribution on missing clocks rather than interpreting sample indices as seconds.
    """
    if type(require_measured_dependency_order) is not bool:
        raise ValueError("require_measured_dependency_order must be boolean")
    if type(include_compositional_findings) is not bool:
        raise ValueError("include_compositional_findings must be boolean")
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    valid_records: list[OperationalEvidenceRecord] = []
    stale_records: list[OperationalEvidenceRecord] = []
    corrupted_ids: list[str] = []
    missing_records: list[tuple[str, str]] = []
    unavailable_records: list[tuple[str, str]] = []
    health_barriers: dict[str, list[OperationalEvidenceRecord]] = {}

    admission = classify_evidence_records(records, ref_now)
    classified = admission.classified
    invalid_identity_records = admission.invalid_identity_count
    invalid_envelope_ids = admission.invalid_envelope_ids
    conflicting_ids = admission.conflicting_ids
    conflicting_identity_records = conflict_digest_overlap = 0
    for rec, state in classified:
        if state == "CORRUPTED":
            corrupted_ids.append(rec.evidence_id)
        if rec.evidence_id in conflicting_ids:
            conflicting_identity_records += 1
            conflict_digest_overlap += state == "CORRUPTED"
            continue
        if state in {"CORRUPTED","INVALID_ENVELOPE"}:
            continue
        if state == "STALE":
            stale_records.append(rec)
        elif state in ("MISSING", "UNAVAILABLE"):
            missing = missing_records if state == "MISSING" else unavailable_records
            missing.append((rec.target_service, rec.source_kind))
            if rec.source_kind == "service_health":
                # A later failed collection on the same source invalidates
                # an older health snapshot as current state. It never supplies
                # a positive or negative health observation.
                try:
                    valid_clock = (rec.observed_at <= rec.ingested_at and
                                   timedelta(seconds=-5) <= ref_now-rec.observed_at
                                   <= timedelta(seconds=rec.freshness_window_seconds))
                except (TypeError, ValueError, OverflowError):
                    valid_clock = False
                if valid_clock:
                    health_barriers.setdefault(rec.target_service, []).append(rec)
        else:
            valid_records.append(rec)

    admitted_records = valid_records
    request_origins = infer_request_origins(valid_records, records, now=ref_now)
    if request_origins is not None:
        valid_records = [rec for rec in valid_records if not _is_request_trace(rec)]
    separately_routed_request_trace_records = len(admitted_records) - len(valid_records)
    native_assessment: dict[str,Any] = {"confirmed": {}, "unresolved": [], "recovered": []}
    if any(r.source_kind in {"timeseries_metrics", "runtime_diagnostics"}
           and "execution_observations" in r.payload for r in valid_records):
        native_assessment = assess_native_database_attempts(
            admitted_records, records, now=ref_now, request_origins=request_origins,
        )
    unresolved_postgresql_attempts = native_assessment["unresolved"]
    recovered_postgresql_attempts = native_assessment["recovered"]
    recovered_log_scopes = recovered_postgresql_log_scopes(
        admitted_records, records, ref_now, recovered_postgresql_attempts, unresolved_postgresql_attempts,
    )

    abstention_reasons: list[str] = []
    primary_kinds = {"service_health", "timeseries_metrics", "postgresql_observation"}
    fresh_pairs = {(r.target_service, r.source_kind) for r in valid_records}
    missing_primary = any(
        kind in primary_kinds and (service, kind) not in fresh_pairs
        for service, kind in missing_records
    )
    if corrupted_ids:
        abstention_reasons.append("CORRUPTED_EVIDENCE_DIGEST")
    if conflicting_ids:
        abstention_reasons.append("CONFLICTING_EVIDENCE_IDENTITY")
    if invalid_identity_records:
        abstention_reasons.append("INVALID_EVIDENCE_IDENTITY")
    if invalid_envelope_ids:
        abstention_reasons.append("INVALID_EVIDENCE_ENVELOPE")
    if stale_records and not valid_records:
        abstention_reasons.append("ALL_EVIDENCE_STALE")
    elif stale_records:
        # A raw multi-service health artifact may legitimately have a stale
        # cached member and an unavailable or fresh sibling. Compare the
        # actual stale sub-observation, never every row sharing its raw ID.
        unreplaced_stale = [
            r for r in stale_records
            if (r.target_service, r.source_kind) not in fresh_pairs
        ]
        if any(r.source_kind in primary_kinds for r in unreplaced_stale):
            abstention_reasons.append("STALE_PRIMARY_TELEMETRY")

    # Build validated directed dependency edges from dependency & trace records.
    edge_set: set[tuple[str, str]] = set()
    edge_sources: dict[tuple[str, str], set[str]] = {}
    trace_error_edges: dict[tuple[str, str], tuple[int, str]] = {}
    for rec in valid_records:
        if rec.source_kind not in {"service_dependencies", "distributed_traces"}:
            continue
        record_edges = named_dependency_edges(rec.payload.get("edges"))
        edge_set.update(record_edges)
        for edge in record_edges:
            edge_sources.setdefault(edge, set()).add(rec.evidence_id)
        if rec.source_kind != "distributed_traces":
            continue
        edge_stats = rec.payload.get("edge_stats")
        if not isinstance(edge_stats, dict):
            continue
        keyed_edges = {edge: f"{edge[0]}->{edge[1]}" for edge in record_edges}
        key_counts = Counter(keyed_edges.values())
        for edge, key in keyed_edges.items():
            # Old summary keys are concatenated strings. Never attribute a
            # shared bucket to either edge, or borrow an edge from another snapshot.
            stats = edge_stats.get(key)
            if key_counts[key] != 1 or not isinstance(stats, dict):
                continue
            errors, calls = stats.get("errors"), stats.get("calls")
            if type(errors) is not int or type(calls) is not int or not 0 < errors <= calls:
                continue
            recovered_scope = recovered_log_scopes.get(edge[1])
            if (recovered_scope is not None and rec.observed_at.isoformat() == recovered_scope["observed_at"]
                    and rec.target_version == recovered_scope["target_version"]):
                bound = (recovered_scope["unresolved_attempt_bounds"]
                         or recovered_scope["caller_attempt_bounds"].get(edge[0]))
                if bound is not None and errors <= bound["errors"] and calls <= bound["calls"]:
                    # Compact counts include attempts, not independently
                    # unresolved operation failures. Do not let a bounded
                    # corroboration merely recount this proven recovered call.
                    continue
            observation = (errors, rec.evidence_id)
            current = trace_error_edges.get(edge)
            # Snapshots can overlap. Keep one bounded corroboration per edge.
            if current is None or observation > current:
                trace_error_edges[edge] = observation

    edges = sorted(edge_set)
    services = sorted(
        {r.target_service for r in valid_records if r.source_kind != "service_dependencies"}
        | {a for a, _ in edges}
        | {b for _, b in edges}
    )

    earlier_direct_epochs, unresolved_direct_transitions = _earlier_direct_epochs(
        classified, valid_records, ref_now,
    )
    superseded_direct_refs = sorted({r.evidence_id for r in valid_records if id(r) in earlier_direct_epochs})
    withheld_direct_heads, unresolved_direct_heads = _unresolved_pinned_direct_heads(
        classified, valid_records, earlier_direct_epochs, ref_now,
    )
    if unresolved_direct_heads and "STALE_PRIMARY_TELEMETRY" in abstention_reasons:
        covered_stale = {(h["service"], h["source_kind"], h["source_id"]) for h in unresolved_direct_heads}
        unreplaced_primary = [
            rec for rec in stale_records
            if rec.source_kind in primary_kinds and (rec.target_service, rec.source_kind) not in fresh_pairs
        ]
        # An independently current fault must remain visible when the only
        # stale primary source is now explicitly an unresolved local scope.
        # Unrelated stale primary telemetry retains the established global
        # abstention boundary.
        if unreplaced_primary and all(
            (rec.target_service, rec.source_kind, rec.source_id) in covered_stale for rec in unreplaced_primary
        ):
            abstention_reasons.remove("STALE_PRIMARY_TELEMETRY")
    by_service: dict[str, list[OperationalEvidenceRecord]] = {s: [] for s in services}
    for rec in valid_records:
        recovered_scope = recovered_log_scopes.get(rec.target_service)
        recovered_log = (rec.source_kind == "application_logs" and recovered_scope is not None
                         and rec.evidence_id in recovered_scope["log_evidence_ids"]
                         and rec.observed_at.isoformat() == recovered_scope["observed_at"]
                         and rec.target_version == recovered_scope["target_version"])
        if (rec.target_service in by_service and id(rec) not in earlier_direct_epochs
                and id(rec) not in withheld_direct_heads and not recovered_log):
            by_service[rec.target_service].append(rec)

    signals = {
        svc: _infer_service_fault_signals(
            svc, by_service[svc], now=ref_now, onset_time=onset_time,
            needs_runtime_evidence=svc == runtime_diagnostics_service,
            health_barriers=health_barriers.get(svc, ()),
        )
        for svc in services
    }

    for svc, proof in recovered_log_scopes.items():
        if svc in signals:
            # Retain observed historical degradation without letting its
            # independently handled attempts certify a current terminal root.
            signals[svc]["degraded_ids"].extend(proof["log_evidence_ids"])

    direct_operation: dict[str, list[dict[str, Any]]] = {}
    if any(
        "functional_observations" in r.payload and (
            r.source_kind == "timeseries_metrics"
            or (r.source_kind == "runtime_diagnostics" and r.source_id == "ops.runtime")
        )
        for r in valid_records
    ):
        # The producer's expected scalar alone is not a causal witness.
        # The bounded replay validates the concrete operation against the
        # realized operands. Exception and elapsed-time observations alone
        # do not become independent local root diagnoses.
        operation_evidence = direct_failure_witnesses(
            admitted_records, records, now=ref_now, request_origins=request_origins,
        )
        direct_operation = {
            svc: [w for w in witnesses if w["mechanism"] in {
                "observed_conditional_operation_mismatch",
            }]
            for svc, witnesses in operation_evidence["confirmed"].items()
        }
        direct_operation = {svc: witnesses for svc, witnesses in direct_operation.items()
                            if witnesses and svc in signals}

    native_database_operations = {
        svc: witnesses for svc, witnesses in native_assessment["confirmed"].items()
        if witnesses and svc in signals
    }
    sqlite_operations = {
        svc: [w for w in witnesses if "sqlite_errorcode" in w]
        for svc, witnesses in native_database_operations.items()
        if any("sqlite_errorcode" in w for w in witnesses)
    }
    postgres_operations = {
        svc: [w for w in witnesses if "sqlstate" in w]
        for svc, witnesses in native_database_operations.items()
        if any("sqlstate" in w for w in witnesses)
    }
    postgres_refs = {
        svc: sorted({ref for witness in witnesses for ref in witness["supporting_evidence_ids"]})
        for svc, witnesses in postgres_operations.items()
    }
    sqlite_refs = {
        svc: {
            fault: sorted({ref for witness in witnesses if witness["fault_class"] == fault
                           for ref in witness["supporting_evidence_ids"]})
            for fault in sorted({w["fault_class"] for w in witnesses})
        }
        for svc, witnesses in sqlite_operations.items()
    }
    sqlite_scopes = {
        "database_contention": ("verified_local_database_concurrency_failure",
                                "observed_local_database_concurrency_failure"),
        "resource_pressure": ("verified_local_database_capacity_failure",
                              "observed_local_database_capacity_failure"),
    }
    # A newly governed bounded queue profile is a measured local admission
    # failure, not a new authorization to adjust CPU, memory, or pool sizes.
    # Independent legacy resource observations retain their incumbent route.
    governed_queue_refs: dict[str, set[str]] = {}
    governed_config_refs: dict[str, set[str]] = {}
    for svc, rows in by_service.items():
        for rec in rows:
            if (rec.source_kind, rec.source_id) not in {
                ("resource_queue_metrics", "ops.resources"),
                ("deployment_config_change", "ops.config"),
            }:
                continue
            pinned = classify_pinned_local_measurement(rec)
            if pinned is not None and pinned.status == "POSITIVE":
                target = governed_queue_refs if rec.source_kind == "resource_queue_metrics" else governed_config_refs
                target.setdefault(svc, set()).add(rec.evidence_id)

    # Retain the original mechanism ranking; a typed direct observation
    # remains more specific than a generic application fault. Replayed local
    # violations make an actual observed fault eligible even when HTTP
    # health is green or a different dependency is also failing.
    direct_operation_refs = {
        svc: sorted({ref for witness in witnesses for ref in witness["supporting_evidence_ids"]})
        for svc, witnesses in direct_operation.items()
    }
    for svc, refs in direct_operation_refs.items():
        sig = signals[svc]
        if not refs:
            continue
        sig["fault_support"]["application_failure"].extend(refs)
        if not sig["direct_faults"]:
            sig["fault_strength"]["application_failure"] = max(4.5, sig["fault_strength"]["application_failure"])
        sig["degraded_ids"].extend(refs)

    # A failed child request is a symptom on that observed edge, not new
    # evidence of its local mechanism. Many callers can share one failure and
    # one receipt; cap the trace modality at its strongest direct edge rather
    # than manufacture a generic application fault or count fan-out as votes.
    strongest_trace: dict[str, tuple[int,str]] = {}
    for (_,callee), witness in trace_error_edges.items():
        if callee not in strongest_trace or witness > strongest_trace[callee]:
            strongest_trace[callee] = witness
    for callee, (err_cnt, trace_ev_id) in sorted(strongest_trace.items()):
        sig = signals.get(callee)
        if sig is None:
            continue
        fault, strength = min(sig["fault_strength"].items(), key=lambda item: (-item[1],item[0]))
        if (strength <= 0 or not sig["fault_support"][fault]
                or fault not in {"dependency_unavailable","database_contention","application_failure"}):
            continue
        if (fault == "application_failure" and any(
            value >= 3.0 for kind,value in sig["fault_strength"].items() if kind != fault
        )):
            # Correlated errors do not arbitrate between independently measured
            # typed local mechanisms and a generic application symptom.
            continue
        sig["fault_support"][fault].append(trace_ev_id)
        sig["fault_strength"][fault] += min(1.5,min(4,err_cnt)*.4) if fault == "application_failure" else min(4,err_cnt)*.5

    direct_modalities = {
        "resource_pressure": "resource_queue_metrics",
        "database_contention": "postgresql_observation",
        "configuration_mismatch": "deployment_config_change",
    }
    disputed_direct: dict[str, set[str]] = {}
    legacy_primary_conflicts: dict[str, set[str]] = {}
    clean_direct: dict[str, set[str]] = {}
    for svc, sig in signals.items():
        for fault, kind in direct_modalities.items():
            rows = [r for r in by_service[svc] if r.source_kind == kind]
            refs = {r.evidence_id for r in rows}
            supports = bool(refs.intersection(sig["fault_support"][fault]))
            counters = bool(refs.intersection(sig["fault_counter"][fault]))
            if supports and counters:
                legacy_primary_conflicts.setdefault(svc, set()).add(fault)
                # Historical unscoped flags are fallible cues. Preserve the
                # incumbent fallback to independent generic application
                # evidence when those cues are disputed. Only opposite
                # explicitly re-evaluated local measurement contracts can
                # activate the stronger incompleteness/selection gate.
                pinned_states = {
                    pinned.status for r in rows
                    if (pinned := classify_pinned_local_measurement(r)) is not None
                    and pinned.fault_class == fault
                }
                if {"POSITIVE", "NEGATIVE"} <= pinned_states:
                    disputed_direct.setdefault(svc, set()).add(fault)
            elif supports and sig["fault_strength"][fault] >= 3.0:
                clean_direct.setdefault(svc, set()).add(fault)

    unresolved_faults: dict[str, set[str]] = {}
    for head in unresolved_direct_heads:
        affected_fault = next(fault for fault, kind in direct_modalities.items() if kind == head["source_kind"])
        unresolved_faults.setdefault(head["service"], set()).add(affected_fault)

    def lacks_independent_current_support(svc: str, fault: str) -> bool:
        if svc not in unresolved_faults:
            return False
        if fault == "application_failure":
            return svc not in direct_operation
        return fault in unresolved_faults[svc] and fault not in signals[svc]["direct_faults"]

    # Identify each service's strongest local fault signal.
    primary_local: dict[str, tuple[FaultClass, float, list[str], list[str]]] = {}
    sqlite_scoped_primary: dict[str, FaultClass] = {}
    postgres_scoped_primary: set[str] = set()
    queue_scoped_primary: set[str] = set()
    config_scoped_primary: set[str] = set()
    for svc, sig in signals.items():
        ranked_faults = sorted(
            sig["fault_strength"].items(),
            key=lambda kv: (-kv[1], kv[0]),
        )
        best_fault, best_score = ranked_faults[0]
        if disputed_direct.get(svc) and clean_direct.get(svc) and (
            best_fault in disputed_direct[svc]
            or (best_fault == "application_failure" and svc not in direct_operation)
        ):
            # An independently measured compatible mechanism remains valid
            # despite a separate disputed observation on the same service.
            # Generic symptoms cannot overrule that direct measurement.
            best_fault, best_score = next(item for item in ranked_faults if item[0] in clean_direct[svc])
        if lacks_independent_current_support(svc, best_fault):
            # Old scoped evidence and generic health/metric echoes cannot
            # crowd out an independently observed, compatible local fault.
            independently_measured = [
                (fault, strength) for fault, strength in ranked_faults
                if strength >= 3.0 and not lacks_independent_current_support(svc, fault)
                and (fault in sig["direct_faults"] or fault == "application_failure" and svc in direct_operation)
            ]
            if independently_measured:
                best_fault, best_score = independently_measured[0]
        if svc in sqlite_refs or svc in postgres_refs:
            # Native terminal codes establish a measured operation failure,
            # not the lock holder or an unrestricted database recovery
            # diagnosis. Preserve a stronger direct, independent mechanism.
            independent_typed = {
                f for f in sig["direct_faults"]
                if f not in disputed_direct.get(svc, ()) and sig["fault_strength"][f] >= 3.0
            }
            if not independent_typed:
                if svc in sqlite_refs:
                    local_fault = min(f for f, refs in sqlite_refs[svc].items() if refs)
                    primary_local[svc] = (local_fault, 5.0, sqlite_refs[svc][local_fault], [])
                    sqlite_scoped_primary[svc] = local_fault
                    sig["degraded_ids"].extend(sqlite_refs[svc][local_fault])
                else:
                    primary_local[svc] = ("database_contention", 5.0, postgres_refs[svc], [])
                    postgres_scoped_primary.add(svc)
                    sig["degraded_ids"].extend(postgres_refs[svc])
                continue
        if best_score >= 3.0:
            # Verify local counter-evidence does not completely contradict a weak single signal.
            sup = list(dict.fromkeys(sig["fault_support"][best_fault]))
            ctr = list(dict.fromkeys(sig["fault_counter"][best_fault]))
            primary_local[svc] = (best_fault, best_score, sup, ctr)
            if best_fault == "resource_pressure" and svc in governed_queue_refs:
                queue_scoped_primary.add(svc)
            if best_fault == "configuration_mismatch" and svc in governed_config_refs:
                config_scoped_primary.add(svc)

    # Dependency-aware causal classification: distinguish ROOT_CAUSE vs SYMPTOM vs CONTRIBUTING_FACTOR.
    temporal_relations: list[dict[str, Any]] = []
    for svc, witnesses in sorted(direct_operation.items()):
        temporal_relations.append({
            "relation": "REPLAYED_LOCAL_OPERATION_FAILURE",
            "service": svc,
            "scope": "observed_operation_not_exclusive_incident_cause",
            "witnesses": witnesses,
            "supporting_evidence_ids": sorted({
                ref for witness in witnesses for ref in witness["supporting_evidence_ids"]
            }),
        })
    for svc, witnesses in sorted(sqlite_operations.items()):
        for fault, refs in sorted(sqlite_refs[svc].items()):
            temporal_relations.append({
                "relation": ("OBSERVED_LOCAL_SQLITE_CONCURRENCY_FAILURE" if fault == "database_contention"
                             else "OBSERVED_LOCAL_SQLITE_CAPACITY_FAILURE"),
                "service": svc,
                "scope": sqlite_scopes[fault][1],
                "witnesses": [w for w in witnesses if w["fault_class"] == fault],
                "supporting_evidence_ids": refs,
            })
    for svc, witnesses in sorted(postgres_operations.items()):
        temporal_relations.append({
            "relation": "OBSERVED_LOCAL_POSTGRESQL_CONCURRENCY_FAILURE",
            "service": svc,
            "scope": "observed_local_postgresql_concurrency_failure",
            "witnesses": witnesses,
            "supporting_evidence_ids": postgres_refs[svc],
        })
    temporal_relations.extend(
        {"relation": "OBSERVED_DIRECT_MEASUREMENT_TRANSITION", **transition}
        for transition in unresolved_direct_transitions
    )
    temporal_relations.extend(
        {"relation": "UNRESOLVED_CURRENT_DIRECT_MEASUREMENT", **head}
        for head in unresolved_direct_heads
    )
    unresolved_head_services = set(unresolved_faults)
    blocked_primary = {
        svc for svc, (fault, _, _, _) in primary_local.items()
        if svc not in sqlite_scoped_primary and svc not in postgres_scoped_primary
        and lacks_independent_current_support(svc, fault)
    }
    # Only services with a local candidate enter the comparison. Paths may
    # still cross an unmeasured intermediate, so keep the full adjacency.
    adjacency: dict[str, set[str]] = {}
    callers_of: dict[str, set[str]] = {svc: set() for svc in services}
    for caller, dep in edges:
        adjacency.setdefault(caller, set()).add(dep)
        callers_of.setdefault(dep, set()).add(caller)
    downstream_map = {
        svc: _reachable_downstream(adjacency, svc).intersection(primary_local).difference(blocked_primary)
        for svc in primary_local
    }

    service_roles: dict[str, HypothesisRole] = {}
    root_services: set[str] = set()
    symptom_services: set[str] = set()
    unresolved_order: set[str] = set()
    measured_changes = ({svc: _sampled_change(by_service[svc]) for svc in services}
                        if require_measured_dependency_order else {})
    witnessed_callers: dict[str, set[str]] = {}

    # Pass 1: Determine which degraded services are explained by a failing downstream dependency.
    for svc in services:
        if svc not in primary_local:
            continue
        if svc in blocked_primary:
            service_roles[svc] = "INSUFFICIENT_EVIDENCE"
            continue
        fault_cls = primary_local[svc][0]
        failing_deps = sorted(downstream_map[svc])
        explained_by_dep = False
        ambiguous_cycle = False
        for dep in failing_deps:
            if require_measured_dependency_order:
                caller_clock, dep_clock = measured_changes[svc], measured_changes[dep]
                order = _measured_precedence(caller_clock, dep_clock)
                if order == "caller_earlier":
                    # This sampled evidence does not support the downstream
                    # candidate explaining the already-measured caller change.
                    continue
                if (order != "dependency_earlier" or (svc, dep) not in trace_error_edges
                        or caller_clock is None or dep_clock is None):
                    if fault_cls == "application_failure" and svc not in direct_operation:
                        unresolved_order.add(svc)
                    continue
                # One observed direct failed edge plus compatible clocked
                # changes is only a path hypothesis; do not bridge unobserved
                # intermediate nodes or claim a counterfactual intervention.
                temporal_relations.append({
                    "relation": "DEPENDENCY_PROPAGATION",
                    "claim_kind": "direct_retrospective_dependency_hypothesis",
                    "root_candidate": dep,
                    "affected_caller": svc,
                    "clock_domain": dep_clock.domain,
                    "dep_run_start_sample": dep_clock.run_start.isoformat(),
                    "dep_run_end_sample": dep_clock.run_end.isoformat(),
                    "caller_run_start_sample": caller_clock.run_start.isoformat(),
                    "caller_run_end_sample": caller_clock.run_end.isoformat(),
                    "supporting_evidence_ids": sorted({*caller_clock.evidence_ids, *dep_clock.evidence_ids,
                                                       trace_error_edges[(svc, dep)][1]}),
                })
                witnessed_callers.setdefault(dep, set()).add(svc)
                if fault_cls == "application_failure" and svc not in direct_operation:
                    explained_by_dep = True
                continue
            svc_off = signals[svc]["earliest_onset_offset"]
            dep_off = signals[dep]["earliest_onset_offset"]
            if svc in downstream_map[dep]:
                # A feedback cycle provides no direction by itself. Require
                # measured onset separation beyond the usual two-second tolerance.
                if svc_off is None or dep_off is None or abs(svc_off - dep_off) <= 2.0:
                    if fault_cls == primary_local[dep][0] == "application_failure" and svc not in direct_operation:
                        ambiguous_cycle = True
                    continue
                if dep_off > svc_off:
                    continue
            elif svc_off is not None and dep_off is not None and dep_off > svc_off + 2.0:
                continue
            temporal_relations.append({
                "relation": "DEPENDENCY_PROPAGATION",
                "root_candidate": dep,
                "affected_caller": svc,
                "dep_onset_offset": dep_off,
                "caller_onset_offset": svc_off,
            })
            # Preserve typed local failures; generic application degradation
            # can instead be explained by the earlier downstream failure.
            if fault_cls == "application_failure" and svc not in direct_operation:
                explained_by_dep = True
        if explained_by_dep:
            service_roles[svc] = "SYMPTOM"
            symptom_services.add(svc)
        elif ambiguous_cycle or svc in unresolved_order:
            service_roles[svc] = "INSUFFICIENT_EVIDENCE"
        else:
            service_roles[svc] = "ROOT_CAUSE"
            root_services.add(svc)

    dependency_only = _observed_dependency_only_callers(
        admitted_records, records, request_origins, now=ref_now,
    )
    demoted_dependency_callers: dict[str, dict[str, Any]] = {}
    for svc, proof in sorted(dependency_only.items()):
        if (service_roles.get(svc) != "ROOT_CAUSE" or primary_local[svc][0] != "application_failure"
                or svc in direct_operation or svc in sqlite_scoped_primary):
            continue
        current_health_clock = signals[svc]["current_health_observed_at"]
        if current_health_clock is not None and current_health_clock.isoformat() != proof["observed_at"]:
            continue
        # This changes only a previously inferred generic caller root.
        # Observed rejection does not identify the underlying dependency cause,
        # nor erase another actually measured typed root.
        service_roles[svc] = "SYMPTOM"
        root_services.discard(svc)
        symptom_services.add(svc)
        demoted_dependency_callers[svc] = proof
        temporal_relations.append({"relation": "OBSERVED_DEPENDENCY_REJECTION", **proof})

    # Separate missing shared dependencies (1-hop AND multi-hop!) from multiple
    # observed local mechanisms. A fork of generic failures alone cannot distinguish them.
    generic_roots = sorted(
        s for s in root_services if primary_local[s][0] == "application_failure" and s not in direct_operation
    )

    if len(generic_roots) >= 2:
        hop_closures = {s: _downstream_closure_with_hops(adjacency, s) for s in generic_roots}
        common_deps: dict[str, tuple[set[str], int]] = {}
        for i, s1 in enumerate(generic_roots):
            c1 = hop_closures[s1]
            for s2 in generic_roots[i + 1 :]:
                c2 = hop_closures[s2]
                for dep in set(c1).intersection(c2):
                    if dep in primary_local or signals[dep]["current_healthy"]:
                        continue
                    callers_hit, max_hops = common_deps.get(dep, (set(), 0))
                    callers_hit.update((s1, s2))
                    common_deps[dep] = (callers_hit, max(max_hops, c1[dep], c2[dep]))
        # Retain minimal (closest) unobserved common downstream dependencies so
        # intermediate unobserved proxies do not double-count behind a leaf root.
        candidate_deps = sorted(common_deps)
        minimal_deps = [
            dep for dep in candidate_deps
            if not any(
                other != dep and dep in _downstream_closure_with_hops(adjacency, other)
                and common_deps[other][0] >= common_deps[dep][0]
                for other in candidate_deps
            )
        ]
        for dep in minimal_deps:
            affected = sorted(common_deps[dep][0])
            if len(affected) < 2:
                continue
            max_hops = common_deps[dep][1]
            support_refs = {ref for s in affected for ref in primary_local[s][2]}
            for edge, src_ids in edge_sources.items():
                if edge[0] in affected or edge[1] == dep:
                    support_refs.update(src_ids)
            temporal_relations.append({
                "relation": "UNRESOLVED_SHARED_DEPENDENCY",
                "dependency": dep,
                "affected_callers": affected,
                "hops": max_hops,
                "request": "service_health",
                "supporting_evidence_ids": sorted(support_refs),
            })
            if "UNOBSERVED_SHARED_DEPENDENCY" not in abstention_reasons:
                abstention_reasons.append("UNOBSERVED_SHARED_DEPENDENCY")
            for svc in affected:
                service_roles[svc] = "INSUFFICIENT_EVIDENCE"

        # Undeclared latent confounder discovery (opt-in): two or more unlinked
        # health-only generic failures occurring within 30s with zero local typed
        # corroboration and either a declared topology or healthy sibling cannot
        # distinguish independent faults from an unmodeled shared infrastructure cause.
        if detect_latent_confounders:
            health_only_unresolved = [
                s for s in generic_roots
                if service_roles.get(s) == "ROOT_CAUSE"
                and not any(
                    signals[s]["by_kind"].get(k)
                    for k in (
                        "application_logs", "timeseries_metrics", "postgresql_observation",
                        "resource_queue_metrics", "deployment_config_change", "runtime_diagnostics",
                    )
                )
                and signals[s]["current_health_observed_at"] is not None
            ]
            has_context = bool(edges) or any(sig["current_healthy"] for sig in signals.values())
            if has_context and len(health_only_unresolved) >= 2:
                stamps = [signals[s]["current_health_observed_at"] for s in health_only_unresolved]
                if (max(stamps) - min(stamps)) <= timedelta(seconds=30):
                    temporal_relations.append({
                        "relation": "LATENT_COMMON_CAUSE_SUSPECTED",
                        "affected_services": health_only_unresolved,
                        "competing_explanations": [
                            "undeclared_shared_dependency_or_regional_outage",
                            "independent_simultaneous_application_faults",
                        ],
                        "required_evidence": [
                            "application_logs",
                            "timeseries_metrics",
                            "resource_queue_metrics",
                            "postgresql_observation",
                            "deployment_config_change",
                            "service_dependencies",
                        ],
                        "supporting_evidence_ids": sorted({
                            ref for s in health_only_unresolved for ref in primary_local[s][2]
                        }),
                    })
                    if "LATENT_COMMON_CAUSE" not in abstention_reasons:
                        abstention_reasons.append("LATENT_COMMON_CAUSE")
                    for svc in health_only_unresolved:
                        service_roles[svc] = "INSUFFICIENT_EVIDENCE"

    # Opposing direct evidence is unresolved, never an alternative path
    # to recommending a generic application repair. A different directly
    # measured compatible mechanism (or bounded arithmetic observation)
    # may survive, but the complete incident root set is not established.
    for svc in sorted(root_services):
        fault = primary_local[svc][0]
        if (
            (fault in legacy_primary_conflicts.get(svc, ()) and svc not in sqlite_scoped_primary
             and svc not in postgres_scoped_primary)
            or (fault == "application_failure" and svc in disputed_direct and svc not in direct_operation)
        ):
            service_roles[svc] = "INSUFFICIENT_EVIDENCE"
            if "CONFLICTING_DIRECT_MEASUREMENTS" not in abstention_reasons:
                abstention_reasons.append("CONFLICTING_DIRECT_MEASUREMENTS")

    # Pass 2: Caller corroboration boosts true downstream root causes; check secondary contributing factors.
    hypotheses: list[CompetingHypothesis] = []
    calibration_failed = False

    def calibrated_ordinal(score: float) -> float | None:
        nonlocal calibration_failed
        if calibrator is None or calibration_failed:
            return None
        try:
            value = calibrator(score)
            if isinstance(value, bool) or not isinstance(value, Real) or not 0 <= value <= 1:
                calibration_failed = True
                return None
            numeric = float(value)
            if not math.isfinite(numeric):
                calibration_failed = True
                return None
            return round(numeric, 4)
        except (ArithmeticError, TypeError, ValueError):
            calibration_failed = True
            return None

    contributing_items: list[dict[str, Any]] = []
    all_missing_by_svc: dict[str, list[str]] = {}
    for svc, kind in missing_records + unavailable_records:
        all_missing_by_svc.setdefault(svc, []).append(kind)

    for svc in services:
        sig = signals[svc]
        missing_kinds = tuple(sorted(set(all_missing_by_svc.get(svc, []))))
        # Check if a root-cause service ALSO has a distinct secondary contributing factor (e.g. resource pressure)
        if svc in primary_local:
            primary_fault, base_score, sup_ids, ctr_ids = primary_local[svc]
            role = service_roles[svc]
            corroborating_callers = (
                sorted(witnessed_callers.get(svc, set())) if require_measured_dependency_order else
                [c for c in sorted(callers_of.get(svc, set()))
                 if c in symptom_services or bool(signals[c]["degraded_ids"])]
            )
            caller_boost = min(2.5, 1.0 * len(corroborating_callers)) if role == "ROOT_CAUSE" else 0.0
            final_score = round(base_score + caller_boost, 4)
            if role == "SYMPTOM":
                final_score = round(base_score * 0.45, 4)
            witness = sig["change_witness"]
            if role == "ROOT_CAUSE" and svc in config_scoped_primary:
                precedence = "verified_local_loaded_revision_mismatch"
            elif witness is not None and primary_fault == "configuration_mismatch":
                temporal_relations.append({
                    "relation": "CHANGE_PRECEDED_DEGRADATION",
                    "service": svc,
                    "changed_at": witness[0].isoformat(),
                    "evidence_id": witness[1],
                })
                precedence = "change_preceded_degradation"
            elif role == "ROOT_CAUSE" and svc in sqlite_scoped_primary:
                precedence = sqlite_scopes[sqlite_scoped_primary[svc]][0]
            elif role == "ROOT_CAUSE" and svc in postgres_scoped_primary:
                precedence = "verified_local_postgresql_concurrency_failure"
            elif role == "ROOT_CAUSE" and svc in queue_scoped_primary:
                precedence = "verified_local_queue_admission_failure"
            elif role == "ROOT_CAUSE" and svc in direct_operation and primary_fault == "application_failure":
                precedence = "verified_conditional_local_operation_failure"
            elif corroborating_callers and role == "ROOT_CAUSE":
                precedence = "downstream_onset_corroborated_by_callers"
            elif role == "SYMPTOM" and svc in demoted_dependency_callers:
                precedence = "observed_dependency_rejection_not_local_origin"
                sup_ids = sorted(set(sup_ids) | set(demoted_dependency_callers[svc]["supporting_evidence_ids"]))
            elif role == "SYMPTOM":
                precedence = "explained_by_downstream_dependency"
            elif role == "INSUFFICIENT_EVIDENCE":
                if svc in unresolved_head_services:
                    precedence = "unresolved_current_direct_measurement"
                elif svc in disputed_direct:
                    precedence = "conflicting_direct_measurements"
                elif svc in root_services:
                    precedence = (
                        "latent_common_cause_suspected" if (
                            primary_fault == "application_failure"
                            and "LATENT_COMMON_CAUSE" in abstention_reasons
                            and "UNOBSERVED_SHARED_DEPENDENCY" not in abstention_reasons
                        )
                        else "unobserved_shared_dependency" if primary_fault == "application_failure"
                        else "conflicting_direct_measurements"
                    )
                else:
                    precedence = ("unresolved_measured_dependency_order" if svc in unresolved_order
                                  else "unresolved_dependency_cycle")
            else:
                precedence = "local_primary_observation"

            scoped_operation = precedence == "verified_conditional_local_operation_failure"
            scoped_sqlite = precedence in {v[0] for v in sqlite_scopes.values()}
            scoped_postgres = precedence == "verified_local_postgresql_concurrency_failure"
            scoped_queue = precedence == "verified_local_queue_admission_failure"
            scoped_config = precedence == "verified_local_loaded_revision_mismatch"
            if scoped_sqlite:
                sup_ids = sqlite_refs[svc][primary_fault]
                ctr_ids = []
                final_score = 5.0
            if scoped_postgres:
                sup_ids = postgres_refs[svc]
                ctr_ids = []
                final_score = 5.0
            if scoped_queue:
                sup_ids = sorted(governed_queue_refs[svc])
                ctr_ids = []
                # Keep the measured queue observation ordinal, not a
                # downstream-correlation boost or calibrated probability.
                final_score = round(base_score, 4)
            if scoped_config:
                sup_ids = sorted(governed_config_refs[svc])
                ctr_ids = []
                final_score = 4.5
            if scoped_operation:
                # A successful HTTP response or quiet log cannot refute a
                # replayed conditional value violation. Conversely correlated
                # caller failures cannot strengthen this bounded proof.
                # Its own replay adjudicates conflicting trial observations.
                sup_ids = direct_operation_refs[svc]
                ctr_ids = []
                final_score = 4.5  # An uncalibrated direct-observation ordinal, not causal probability.
            cal_prob = None if (scoped_operation or scoped_sqlite or scoped_postgres or scoped_queue
                                or scoped_config or svc in blocked_primary) else calibrated_ordinal(final_score)
            hypotheses.append(CompetingHypothesis(
                hypothesis_id=f"hyp-{svc}-{primary_fault}",
                service=svc,
                fault_class=primary_fault,
                role=role,
                ordinal_score=final_score,
                supporting_evidence_ids=tuple(sup_ids),
                contradictory_evidence_ids=tuple(ctr_ids),
                missing_evidence_kinds=missing_kinds,
                temporal_precedence=precedence,
                rationale=(
                    (f"Degraded services share no declared failing dependency; collect local logs/metrics/witnesses before attributing {svc}."
                     if precedence == "latent_common_cause_suspected" else
                     f"Check the shared dependency before attributing a local failure to {svc}."
                     if precedence == "unobserved_shared_dependency" else
                     f"Resolve opposing primary measurements of {', '.join(sorted(disputed_direct.get(svc, (primary_fault,))))} on {svc}."
                     if precedence == "conflicting_direct_measurements" else
                     f"Current direct measurements at {svc} are unavailable, incompatible or unresolved."
                     if precedence == "unresolved_current_direct_measurement" else
                     f"Available observations do not resolve dependency order for {svc}."
                     if svc in unresolved_order else
                     f"Failing dependencies form a cycle around {svc} without a clear onset order.")
                    if role == "INSUFFICIENT_EVIDENCE"
                    else f"Replaying the supplied local operation over its observed inputs disagrees with the observed result at {svc}. This does not establish the complete incident root set."
                    if precedence == "verified_conditional_local_operation_failure"
                    else f"SQLite returned a measured concurrency failure in a local invocation at {svc}; the independent lock holder and complete incident cause are not established."
                    if precedence == "verified_local_database_concurrency_failure"
                    else f"SQLite returned a measured capacity rejection at {svc}; host resource cause and complete incident cause are not established."
                    if precedence == "verified_local_database_capacity_failure"
                    else f"PostgreSQL returned an observed terminal concurrency failure at {svc}; the competing transaction and complete incident cause are not established."
                    if precedence == "verified_local_postgresql_concurrency_failure"
                    else f"A bounded local queue refused an actual enqueue at {svc}; this is a local admission failure, not proof of the complete incident cause."
                    if precedence == "verified_local_queue_admission_failure"
                    else f"The observed loaded revision at {svc} differs from its registered expected revision; the complete incident cause is not established."
                    if precedence == "verified_local_loaded_revision_mismatch"
                    else f"Observed invocations at {svc} rejected actual dependency results; the underlying incident origin is unresolved."
                    if precedence == "observed_dependency_rejection_not_local_origin"
                    else f"{svc} exhibits corroborated {primary_fault} ({len(sup_ids)} fresh evidence records"
                    + (f", corroborated by callers {corroborating_callers}" if corroborating_callers and role == "ROOT_CAUSE" else "")
                    + ")."
                ),
                calibrated_probability=cal_prob,
                is_calibrated_probability=cal_prob is not None,
            ))

            # Secondary contributing factors on the same service (e.g., resource_pressure amplifying DB contention)
            for alt_fault, alt_score in sorted(sig["fault_strength"].items(), key=lambda kv: (-kv[1], kv[0])):
                if alt_fault == primary_fault:
                    continue
                if alt_fault in sqlite_refs.get(svc, {}):
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=5.0,
                        supporting_evidence_ids=tuple(sqlite_refs[svc][alt_fault]),
                        contradictory_evidence_ids=(),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence=sqlite_scopes[alt_fault][0],
                        rationale=(
                            f"A local SQLite invocation at {svc} returned an actual {alt_fault} result. "
                            f"The separate {primary_fault} diagnosis remains; incident contribution is unproven."
                        ),
                    ))
                    continue
                if alt_fault == "database_contention" and svc in postgres_refs:
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=5.0,
                        supporting_evidence_ids=tuple(postgres_refs[svc]),
                        contradictory_evidence_ids=(),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="verified_local_postgresql_concurrency_failure",
                        rationale=(f"A local PostgreSQL invocation at {svc} returned a native terminal "
                                   "concurrency failure; incident contribution is not established."),
                    ))
                    continue
                if alt_fault == "resource_pressure" and svc in governed_queue_refs:
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=round(alt_score, 4),
                        supporting_evidence_ids=tuple(sorted(governed_queue_refs[svc])),
                        contradictory_evidence_ids=(),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="verified_local_queue_admission_failure",
                        rationale=f"A local queue refused an observed enqueue at {svc}; incident contribution is not established.",
                    ))
                    continue
                if alt_fault == "configuration_mismatch" and svc in governed_config_refs:
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=4.5,
                        supporting_evidence_ids=tuple(sorted(governed_config_refs[svc])),
                        contradictory_evidence_ids=(),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="verified_local_loaded_revision_mismatch",
                        rationale=f"The actual loaded revision at {svc} differs from its registered expectation; incident contribution is not established.",
                    ))
                    continue
                if alt_fault == "application_failure" and svc in direct_operation_refs:
                    # Keep an independently replayed local operation defect
                    # visible alongside a more specific typed primary. Neither
                    # HTTP health nor the typed primary refutes the operation,
                    # and co-occurrence does not establish contribution to the
                    # incident. This is not a second independent root cause.
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=4.5,
                        supporting_evidence_ids=tuple(direct_operation_refs[svc]),
                        contradictory_evidence_ids=(),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="verified_conditional_local_operation_failure",
                        rationale=(
                            f"The replayed local operation at {svc} disagrees with its observed result "
                            f"given the realized inputs. The separate {primary_fault} is retained; "
                            "the local operation's contribution to the incident is not established."
                        ),
                    ))
                    continue
                alt_sup = tuple(dict.fromkeys(sig["fault_support"][alt_fault]))
                alt_ctr = tuple(dict.fromkeys(sig["fault_counter"][alt_fault]))
                if alt_fault in unresolved_faults.get(svc, ()) and lacks_independent_current_support(svc, alt_fault):
                    if alt_sup:
                        hypotheses.append(CompetingHypothesis(
                            hypothesis_id=f"hyp-{svc}-{alt_fault}",
                            service=svc,
                            fault_class=alt_fault,
                            role="INSUFFICIENT_EVIDENCE",
                            ordinal_score=0.0,
                            supporting_evidence_ids=alt_sup,
                            contradictory_evidence_ids=alt_ctr,
                            missing_evidence_kinds=missing_kinds,
                            temporal_precedence="unresolved_current_direct_measurement",
                            rationale=f"Current direct measurements of {alt_fault} on {svc} remain unresolved.",
                        ))
                    continue
                if alt_fault in disputed_direct.get(svc, ()):
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="INSUFFICIENT_EVIDENCE",
                        ordinal_score=0.0,
                        supporting_evidence_ids=alt_sup,
                        contradictory_evidence_ids=alt_ctr,
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="conflicting_direct_measurements",
                        rationale=f"Opposite admitted measurements of {alt_fault} on {svc} remain unresolved.",
                    ))
                    continue
                if alt_score >= 3.0 and alt_sup:
                    # Distinct strong secondary mechanism on same service -> contributing factor!
                    alt_role: HypothesisRole = "CONTRIBUTING_FACTOR"
                    contributing_items.append({
                        "service": svc,
                        "fault_class": alt_fault,
                        "ordinal_score": round(alt_score, 4),
                        "supporting_evidence_ids": list(alt_sup),
                    })
                    alt_probability = calibrated_ordinal(alt_score)
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role=alt_role,
                        ordinal_score=round(alt_score, 4),
                        supporting_evidence_ids=alt_sup,
                        contradictory_evidence_ids=alt_ctr,
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="co_occurring_secondary_factor",
                        rationale=f"{svc} shows co-occurring {alt_fault} contributing alongside {primary_fault}.",
                        calibrated_probability=alt_probability,
                        is_calibrated_probability=alt_probability is not None,
                    ))
                elif alt_ctr:
                    # Explicitly record refuted competing hypothesis backed ONLY by real observed counter-evidence.
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{alt_fault}",
                        service=svc,
                        fault_class=alt_fault,
                        role="REFUTED",
                        ordinal_score=0.0,
                        supporting_evidence_ids=alt_sup,
                        contradictory_evidence_ids=alt_ctr,
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="refuted_by_observation",
                        rationale=f"Fresh observations contradict {alt_fault} on {svc}.",
                    ))
        else:
            # Check if a non-root service has a moderate resource pressure / recent change acting as contributing factor
            for cf_fault in ("resource_pressure", "configuration_mismatch"):
                cf_score = sig["fault_strength"][cf_fault]
                cf_sup = tuple(dict.fromkeys(sig["fault_support"][cf_fault]))
                if 1.5 <= cf_score < 3.0 and cf_sup and root_services:
                    contributing_items.append({
                        "service": svc,
                        "fault_class": cf_fault,
                        "ordinal_score": round(cf_score, 4),
                        "supporting_evidence_ids": list(cf_sup),
                    })
                    hypotheses.append(CompetingHypothesis(
                        hypothesis_id=f"hyp-{svc}-{cf_fault}",
                        service=svc,
                        fault_class=cf_fault,
                        role="CONTRIBUTING_FACTOR",
                        ordinal_score=round(cf_score, 4),
                        supporting_evidence_ids=cf_sup,
                        contradictory_evidence_ids=tuple(dict.fromkeys(sig["fault_counter"][cf_fault])),
                        missing_evidence_kinds=missing_kinds,
                        temporal_precedence="co_occurring_secondary_factor",
                        rationale=f"{svc} shows {cf_fault} as a secondary contributing factor.",
                    ))
            # Health observations remain in evidence, not the competing cause list.
            if sig["degraded_ids"] or sig["ambiguous_health_ids"] or missing_kinds:
                hypotheses.append(CompetingHypothesis(
                    hypothesis_id=f"hyp-{svc}-insufficient",
                    service=svc,
                    fault_class="unknown_degradation",
                    role="INSUFFICIENT_EVIDENCE",
                    ordinal_score=0.0,
                    supporting_evidence_ids=tuple(sig["degraded_ids"] + sig["ambiguous_health_ids"]),
                    contradictory_evidence_ids=(),
                    missing_evidence_kinds=missing_kinds,
                    temporal_precedence="insufficient_evidence",
                    rationale=f"Available evidence for {svc} is insufficient to establish or refute a root cause.",
                ))

    # Explicit producer-scoped typed observations with invalid counter/state
    # semantics are not negative evidence. Even a successful HTTP response
    # cannot establish an all-clear while such a measurement is unresolved.
    # Independently supported roots keep their existing diagnostic paths.
    invalid_scoped_typed_refs = sorted({
        rec.evidence_id for rec in valid_records
        if (measurement := classify_pinned_local_measurement(rec)) is not None
        and measurement.status == "INVALID"
    })

    # Detect uncorroborated degradation or missing telemetry -> ABSTAIN safely.
    any_degraded = any(bool(sig["degraded_ids"]) for sig in signals.values())
    if require_measured_dependency_order and any(
        service_roles.get(svc) == "INSUFFICIENT_EVIDENCE" for svc in unresolved_order
    ):
        abstention_reasons.append("UNRESOLVED_MEASURED_DEPENDENCY_ORDER")
    if not root_services and any(sig["ambiguous_health_ids"] for sig in signals.values()):
        abstention_reasons.append("AMBIGUOUS_PRIMARY_HEALTH")
    if not valid_records:
        abstention_reasons.append("NO_VALID_FRESH_EVIDENCE")
    if any_degraded and not root_services and not abstention_reasons:
        abstention_reasons.append("DEGRADATION_WITHOUT_CORROBORATED_ROOT_CAUSE")
    # If all non-dependency observations for degraded services are missing/unavailable, abstain.
    if unavailable_records and not root_services and not any(sig["healthy_ids"] for sig in signals.values()):
        abstention_reasons.append("CRITICAL_OBSERVATIONS_UNAVAILABLE")

    # Calibration is optional metadata, never evidence that changes the
    # ranking or the recovery boundary. One invalid outcome invalidates the
    # report's calibration display, not the already-supported ordinal scores.
    if calibration_failed:
        hypotheses = [replace(h, calibrated_probability=None, is_calibrated_probability=False)
                      for h in hypotheses]
    has_calibrated_probabilities = any(h.is_calibrated_probability for h in hypotheses)
    calibration_status = (
        "INVALID_CALIBRATOR_OUTPUT" if calibration_failed else
        ("PER_HYPOTHESIS_OUTPUT" if has_calibrated_probabilities else "NO_CALIBRATABLE_HYPOTHESES")
    )
    hypotheses_sorted = tuple(
        sorted(
            hypotheses,
            key=lambda h: (
                0 if h.role == "ROOT_CAUSE" else (1 if h.role == "CONTRIBUTING_FACTOR" else (2 if h.role == "SYMPTOM" else 3)),
                -h.ordinal_score,
                h.service,
                h.fault_class,
            ),
        )
    )

    root_hyps = [h for h in hypotheses_sorted if h.role == "ROOT_CAUSE"]
    if unresolved_direct_heads and not root_hyps:
        abstention_reasons.append("CURRENT_DIRECT_MEASUREMENT_UNRESOLVED")
    if unresolved_direct_transitions and not root_hyps:
        abstention_reasons.append("DIRECT_MEASUREMENT_TRANSITION_UNRESOLVED")
    if demoted_dependency_callers and not root_hyps:
        abstention_reasons.append("UNRESOLVED_PROPAGATION_ORIGIN")
    if unresolved_postgresql_attempts and not root_hyps:
        abstention_reasons.append("UNRESOLVED_POSTGRESQL_ATTEMPT_OUTCOME")
    if recovered_postgresql_attempts and not root_hyps:
        abstention_reasons.append("OBSERVED_RECOVERED_ATTEMPTS_INCOMPLETE_CAUSE")
    symptom_hyps = [h for h in hypotheses_sorted if h.role == "SYMPTOM"]

    if abstention_reasons:
        decision: Literal["RECOMMEND_RECOVERY", "NO_FAULT_CONFIRMED", "ABSTAIN"] = "ABSTAIN"
        recommendations: tuple[RecoveryRecommendation, ...] = ()
        root_out: tuple[dict[str, Any], ...] = ()
    elif root_hyps:
        decision = "RECOMMEND_RECOVERY"
        root_out = tuple(
            {
                "service": h.service,
                "fault_class": h.fault_class,
                "ordinal_score": h.ordinal_score,
                "calibrated_probability": h.calibrated_probability,
                "supporting_evidence_ids": list(h.supporting_evidence_ids),
                **({"scope": "observed_operation_given_realized_inputs", "incident_cause_certificate": False}
                   if h.fault_class == "application_failure" and h.service in direct_operation else {}),
                **({"scope": sqlite_scopes[h.fault_class][1], "incident_cause_certificate": False}
                   if h.fault_class == sqlite_scoped_primary.get(h.service) else {}),
                **({"scope": "observed_local_postgresql_concurrency_failure", "incident_cause_certificate": False}
                   if h.fault_class == "database_contention" and h.service in postgres_scoped_primary else {}),
                **({"scope": "observed_local_queue_admission_failure", "incident_cause_certificate": False}
                   if h.fault_class == "resource_pressure" and h.service in queue_scoped_primary else {}),
                **({"scope": "observed_local_loaded_revision_mismatch", "incident_cause_certificate": False}
                   if h.fault_class == "configuration_mismatch" and h.service in config_scoped_primary else {}),
            }
            for h in root_hyps
        )
        recs = []
        for h in root_hyps:
            tmpl = RECOVERY_TEMPLATES.get(h.fault_class)
            if (h.fault_class == "application_failure" and h.service in direct_operation
                    or h.fault_class == sqlite_scoped_primary.get(h.service)
                    or h.fault_class == "database_contention" and h.service in postgres_scoped_primary
                    or h.fault_class == "resource_pressure" and h.service in queue_scoped_primary
                    or h.fault_class == "configuration_mismatch" and h.service in config_scoped_primary):
                # Replayed operation evidence diagnoses a fault; it has not
                # qualified a new recovery action or incident intervention.
                continue
            if tmpl is not None and h.supporting_evidence_ids:
                recs.append(RecoveryRecommendation(
                    target_service=h.service,
                    fault_class=h.fault_class,
                    action_objective=tmpl["action_objective"],
                    supporting_evidence_ids=h.supporting_evidence_ids,
                    required_authorization=tmpl["required_authorization"],
                    rollback_plan=tmpl["rollback_plan"],
                    postcondition_checks=tuple(tmpl["postcondition_checks"]),
                    auto_execute=False,
                ))
        recommendations = () if (demoted_dependency_callers or unresolved_direct_transitions
                                 or unresolved_direct_heads or postgres_operations
                                 or unresolved_postgresql_attempts or recovered_postgresql_attempts) else tuple(recs)
    elif not any_degraded and any(sig["healthy_ids"] for sig in signals.values()) and not unavailable_records:
        if missing_primary:
            decision = "ABSTAIN"
            abstention_reasons.append("MISSING_PRIMARY_TELEMETRY")
        elif any(sig["ambiguous_health_ids"] for sig in signals.values()):
            decision = "ABSTAIN"
            abstention_reasons.append("AMBIGUOUS_PRIMARY_HEALTH")
        elif invalid_scoped_typed_refs:
            decision = "ABSTAIN"
            abstention_reasons.append("INVALID_SCOPED_TYPED_MEASUREMENT")
        else:
            decision = "NO_FAULT_CONFIRMED"
        root_out = ()
        recommendations = ()
    else:
        decision = "ABSTAIN"
        abstention_reasons.append("INSUFFICIENT_OBSERVATION_COVERAGE")
        root_out = ()
        recommendations = ()

    compositional = {}
    if include_compositional_findings:
        from backend.investigator.partial_findings import compose_local_findings

        compositional["compositional_findings"] = compose_local_findings(
            [rec for rec in valid_records if id(rec) not in withheld_direct_heads],
            records, now=ref_now, hypotheses=hypotheses_sorted,
            relations=temporal_relations, decision=decision,
        )

    return InvestigationReport(
        decision=decision,
        root_causes=root_out,
        contributing_factors=tuple(contributing_items),
        symptoms=tuple(
            {
                "service": h.service,
                "fault_class": h.fault_class,
                "ordinal_score": h.ordinal_score,
                "supporting_evidence_ids": list(h.supporting_evidence_ids),
            }
            for h in symptom_hyps
        ),
        hypotheses=hypotheses_sorted,
        recommendations=recommendations,
        multi_fault_detected=len(root_out) >= 2,
        abstention_reasons=tuple(sorted(set(abstention_reasons))),
        evidence_summary={
            **compositional,
            **({"request_origin_findings": request_origins} if request_origins is not None else {}),
            **({"root_set_complete": False, "root_set_scope": "unresolved_direct_measurement_conflict",
                "disputed_direct_mechanisms": {svc: sorted(faults) for svc, faults in sorted(disputed_direct.items())}}
               if disputed_direct else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_local_operation_diagnoses"}
               if direct_operation and not disputed_direct else {}),
            **({"root_set_complete": False,
                "root_set_scope": ("observed_local_database_failures"
                                   if any("resource_pressure" in faults for faults in sqlite_refs.values())
                                   else "observed_local_database_concurrency_failures")}
               if sqlite_operations and not direct_operation and not disputed_direct else {}),
            **({"root_set_complete": False, "postgresql_terminal_observations": [
                w for _, witnesses in sorted(postgres_operations.items()) for w in witnesses
            ]} if postgres_operations else {}),
            **({"root_set_scope": "observed_local_postgresql_failures"}
               if postgres_operations and not sqlite_operations and not governed_queue_refs
               and not governed_config_refs and not direct_operation and not disputed_direct else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_local_queue_admission_failures"}
               if governed_queue_refs and not sqlite_operations and not direct_operation and not disputed_direct else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_local_loaded_revision_mismatches"}
               if governed_config_refs and not governed_queue_refs and not sqlite_operations
               and not direct_operation and not disputed_direct else {}),
            **({"superseded_direct_evidence_ids": superseded_direct_refs} if superseded_direct_refs else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_dependency_rejection_incomplete_cause",
                "unresolved_observed_dependency_rejections": list(demoted_dependency_callers.values())}
               if demoted_dependency_callers else {}),
            **({"invalid_scoped_typed_measurement_ids": invalid_scoped_typed_refs}
               if invalid_scoped_typed_refs else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_direct_transition_incomplete_cause",
                "unresolved_direct_measurement_transitions": unresolved_direct_transitions}
               if unresolved_direct_transitions else {}),
            **({"root_set_complete": False, "root_set_scope": "unresolved_current_direct_measurements",
                "unresolved_direct_measurement_heads": unresolved_direct_heads}
               if unresolved_direct_heads else {}),
            **({"root_set_complete": False, "root_set_scope": "observed_recovered_postgresql_attempts",
                "recovered_postgresql_attempts": recovered_postgresql_attempts}
               if recovered_postgresql_attempts else {}),
            **({"recovered_postgresql_log_scopes": list(recovered_log_scopes.values())}
               if recovered_log_scopes or recovered_postgresql_attempts else {}),
            **({"root_set_complete": False, "root_set_scope": "unresolved_postgresql_attempt_outcomes",
                "unresolved_postgresql_attempts": unresolved_postgresql_attempts}
               if unresolved_postgresql_attempts else {}),
            "total_records": len(records),
            "fresh_valid": len(valid_records),
            "evidence_admission_ledger": describe_evidence_admission(
                admission, separately_routed_request_trace_records=separately_routed_request_trace_records,
            ),
            "stale": len(stale_records),
            "corrupted": len(corrupted_ids),
            "missing": len(missing_records),
            "unavailable": len(unavailable_records),
            **({"superseded_health_evidence_ids": sorted({eid for sig in signals.values()
                                                        for eid in sig["superseded_health_ids"]})}
               if any(sig["superseded_health_ids"] for sig in signals.values()) else {}),
            **({"unresolved_health_evidence_ids": sorted({eid for sig in signals.values()
                                                        for eid in sig["ambiguous_health_ids"]})}
               if any(sig["ambiguous_health_ids"] for sig in signals.values()) else {}),
            **({"calibration_status": calibration_status,
                "calibration_scope": "per_hypothesis_not_complete_root_set"} if calibrator is not None else {}),
            **({"root_set_complete": False, "root_set_scope": "measured_dependency_order_hypotheses"}
               if require_measured_dependency_order and not disputed_direct and not demoted_dependency_callers
               and not unresolved_direct_transitions and not unresolved_direct_heads else {}),
            **({"conflicting_identities": len(conflicting_ids),
                "conflicting_identity_records": conflicting_identity_records,
                "identity_conflict_digest_overlap": conflict_digest_overlap} if conflicting_ids else {}),
            **({"invalid_identity_records": invalid_identity_records} if invalid_identity_records else {}),
            **({"invalid_envelope_ids": sorted(set(invalid_envelope_ids)),
                "invalid_envelope_records": len(invalid_envelope_ids)} if invalid_envelope_ids else {}),
        },
        temporal_relations=tuple(temporal_relations),
        dependency_edges=tuple([a, b] for a, b in edges),
        score_kind=("calibrated_probability_plus_ordinal" if has_calibrated_probabilities
                    else "uncalibrated_ordinal_causal_score"),
        is_calibrated_probability=has_calibrated_probabilities,
    )


def health_witnesses(records: Sequence[OperationalEvidenceRecord], now: datetime) -> set[EvidenceSourceKind]:
    """Select checks from fresh observed symptoms only. Hints cannot confirm a cause."""
    wanted: set[EvidenceSourceKind] = set()
    for rec in records:
        if (not _valid_citation_scope(rec) or rec.source_kind != "service_health" or not _valid_evidence_envelope(rec)
                or rec.freshness(now) != "FRESH"):
            continue
        state = _health_outcome(rec, now)
        if state == "UNREACHABLE":
            wanted.add("service_dependencies")
        body = rec.payload.get("body_fields")
        if state != "DEGRADED" or not isinstance(body, dict):
            continue
        raw_dep = body.get("dependency", "")
        if not _is_injection_text(raw_dep) and str(raw_dep).lower() in {"unavailable", "down", "error"}:
            wanted.add("service_dependencies")
        raw_db = body.get("database", "")
        if not _is_injection_text(raw_db) and str(raw_db).lower() in {"unhealthy", "contended", "timeout", "migration_required"}:
            wanted.add("postgresql_observation")
        raw_error = body.get("error", "")
        if _is_injection_text(raw_error):
            continue
        error = str(raw_error).lower()
        if "config" in error or ("mismatch" in error and "txn" not in error):
            wanted.add("deployment_config_change")
        if any(token in error for token in ("queue", "pool", "overload")):
            wanted.add("resource_queue_metrics")
        if any(token in error for token in (
            "dns", "servfail", "nxdomain", "bgp", "routing", "route flap",
            "replication", "wal ", "settlement", "txn mismatch", "2pc", "distributed txn",
            "ledger", "balance drift", "reconcil", "duplicate txn", "idempotency",
            "auth decline", "payment auth", "fib mismatch", "rib", "plane diverg",
        )):
            wanted.add("application_logs")
        if any(token in error for token in (
            "packet loss", "pkt_loss", "link deg", "jitter", "rtt spike",
            "congestion", "buffer full", "ecn", "intermittent", "flap", "crc error",
        )):
            wanted.add("timeseries_metrics")
    return wanted


_DIRECT_MECHANISM_KINDS: dict[str, frozenset[EvidenceSourceKind]] = {
    "database_contention": frozenset({"postgresql_observation"}),
    "configuration_mismatch": frozenset({"deployment_config_change"}),
    "resource_pressure": frozenset({"resource_queue_metrics"}),
    "replication_failure": frozenset({"application_logs", "timeseries_metrics"}),
    "settlement_delay": frozenset({"application_logs", "timeseries_metrics"}),
    "distributed_txn_inconsistency": frozenset({"application_logs"}),
    "payment_authorization_failure": frozenset({"application_logs"}),
    "ledger_inconsistency": frozenset({"application_logs", "postgresql_observation"}),
    "reconciliation_mismatch": frozenset({"application_logs"}),
    "duplicate_processing": frozenset({"application_logs"}),
    "routing_instability": frozenset({"application_logs", "timeseries_metrics"}),
    "dns_failure": frozenset({"application_logs", "timeseries_metrics"}),
    "control_data_plane_inconsistency": frozenset({"application_logs", "deployment_config_change"}),
    "packet_loss": frozenset({"timeseries_metrics", "application_logs"}),
    "link_degradation": frozenset({"timeseries_metrics", "application_logs"}),
    "network_congestion": frozenset({"timeseries_metrics", "resource_queue_metrics", "application_logs"}),
    "intermittent_connectivity": frozenset({"timeseries_metrics", "application_logs"}),
    "sqlite_schema": frozenset({"runtime_diagnostics"}),
    "postgres_schema": frozenset({"runtime_diagnostics"}),
    "service_process_stopped": frozenset({"runtime_diagnostics"}),
}

_WITNESS_FOR_MECHANISM_KIND: tuple[EvidenceSourceKind, ...] = (
    "postgresql_observation",
    "resource_queue_metrics",
    "deployment_config_change",
    "application_logs",
    "timeseries_metrics",
    "distributed_traces",
    "runtime_diagnostics",
)


def _degraded_service_uncertainty(
    collected: Sequence[OperationalEvidenceRecord],
    ref_now: datetime,
    available_kinds: set[EvidenceSourceKind],
    probed_kinds: set[EvidenceSourceKind],
) -> tuple[dict[str, dict[EvidenceSourceKind, float]], list[str]]:
    """Compute per-service posterior probability that each unprobed kind explains a degraded service.

    Models service_health's actual observability without dataset-specific rules:
    - Health hints for uncorroborated mechanisms (DB, queue, logs, metrics) yield high p (0.92).
    - A config mismatch already reported directly in service_health is provisionally identified
      (score 3.5 >= 3.0), so direct config verification carries lower identification uncertainty (0.22)
      than completely unidentified degraded siblings.
    - Unhinted degraded services retain uniform mass slightly favoring modalities that cannot be
      inferred from service_health alone (DB, resource, logs, metrics) over health-observable config.
    - Observed negative probes eliminate their mechanism and raise surviving unprobed posteriors.
    """
    admission = classify_evidence_records(collected, ref_now)
    fresh = admission.fresh_records
    historical, _ = _earlier_direct_epochs(admission.classified, fresh, ref_now)
    withheld, _ = _unresolved_pinned_direct_heads(admission.classified, fresh, historical, ref_now)
    # A historical typed positive cannot suppress collection of evidence for
    # a current unresolved mechanism. Keep the same admission as diagnosis.
    fresh = tuple(r for r in fresh if id(r) not in withheld)
    direct_confirmed: set[str] = set()
    degraded_services: dict[str, dict[str, Any]] = {}
    hinted_kinds: dict[str, set[EvidenceSourceKind]] = {}
    health_config_seen: set[str] = set()

    for r in fresh:
        svc = r.target_service
        if r.source_kind == "service_health":
            outcome = _health_outcome(r, ref_now)
            if outcome == "DEGRADED":
                body = r.payload.get("body_fields")
                degraded_services[svc] = body if isinstance(body, dict) else {}
                svc_w = health_witnesses([r], ref_now)
                hinted_kinds.setdefault(svc, set()).update(svc_w)
                if "deployment_config_change" in svc_w:
                    health_config_seen.add(svc)
        elif r.source_kind == "postgresql_observation":
            pinned = classify_pinned_local_measurement(r)
            if pinned is not None:
                if pinned.status == "POSITIVE":
                    direct_confirmed.add(svc)
                continue
            p = r.payload
            if p.get("reachable") is False or p.get("contended") is True or int(p.get("lock_waiting_queries", 0)) > 0 or int(p.get("ungranted_locks", 0)) > 0:
                direct_confirmed.add(svc)
        elif r.source_kind == "resource_queue_metrics":
            pinned = classify_pinned_local_measurement(r)
            if pinned is not None:
                if pinned.status == "POSITIVE":
                    direct_confirmed.add(svc)
            elif r.payload.get("saturated") is True:
                direct_confirmed.add(svc)
        elif r.source_kind == "deployment_config_change":
            pinned = classify_pinned_local_measurement(r)
            if pinned is not None:
                if pinned.status == "POSITIVE":
                    direct_confirmed.add(svc)
            elif r.payload.get("config_mismatch") is True:
                direct_confirmed.add(svc)
        elif r.source_kind == "application_logs":
            p = r.payload
            if int(p.get("error_count", 0)) > 0 and float(p.get("error_ratio", 0.0)) >= 0.05:
                cats = p.get("error_categories")
                if isinstance(cats, dict) and any(
                    isinstance(k, str) and not _is_injection_text(k) and type(v) is int and v > 0
                    for k, v in cats.items()
                ):
                    direct_confirmed.add(svc)
        elif r.source_kind == "timeseries_metrics" and r.payload.get("anomalous") is True:
            scores = r.payload.get("indicator_scores")
            if isinstance(scores, dict) and any(
                isinstance(d, dict) and _finite_observed_number(d.get("score")) and d["score"] >= 2.5
                for d in scores.values()
            ):
                direct_confirmed.add(svc)
        elif r.source_kind == "runtime_diagnostics":
            if r.payload.get("process_running") is False or r.payload.get("schema_present") is False:
                direct_confirmed.add(svc)

    # Check if service_health is unavailable on any target (e.g. disputed direct evidence).
    health_unavailable = any(
        r.source_kind == "service_health" and r.availability in {"UNAVAILABLE", "MISSING"}
        for r in collected
    )
    unprobed = [k for k in _WITNESS_FOR_MECHANISM_KIND if k in available_kinds and k not in probed_kinds]
    beliefs: dict[str, dict[EvidenceSourceKind, float]] = {}
    unresolved: list[str] = []

    if health_unavailable and not degraded_services and not direct_confirmed:
        # No reliable health observation: treat direct probes uniformly to surface conflicts/faults.
        unresolved.append("__health_unavailable__")
        beliefs["__health_unavailable__"] = {k: 0.50 for k in unprobed}
        return beliefs, unresolved

    # Count how many unprobed direct kinds were already checked negatively (explaining-away boost).
    probed_direct_count = sum(1 for k in _WITNESS_FOR_MECHANISM_KIND if k in probed_kinds)
    neg_boost = 1.0 + 0.18 * probed_direct_count

    for svc in sorted(degraded_services):
        if svc in direct_confirmed:
            # Check if a DIFFERENT hinted mechanism on the same service remains unprobed.
            rem_hints = [k for k in hinted_kinds.get(svc, ()) if k in unprobed]
            if rem_hints:
                unresolved.append(svc)
                beliefs[svc] = {k: (0.85 if k in rem_hints else 0.0) for k in unprobed}
            continue
        unresolved.append(svc)
        hints = hinted_kinds.get(svc, set())
        svc_belief: dict[EvidenceSourceKind, float] = {}
        uncorrob_hints = {k for k in hints if k in unprobed and not (k == "deployment_config_change" and svc in health_config_seen)}
        if uncorrob_hints:
            for k in unprobed:
                if k in uncorrob_hints:
                    svc_belief[k] = 0.92
                elif k == "deployment_config_change" and svc in health_config_seen:
                    svc_belief[k] = 0.22
                else:
                    svc_belief[k] = 0.08
        elif svc in health_config_seen:
            # Provisionally classified via service_health; verifying config carries lower priority
            # than identifying completely unexplained siblings.
            for k in unprobed:
                svc_belief[k] = 0.22 if k == "deployment_config_change" else 0.05
        else:
            # Unhinted degraded service: posterior favors mechanisms NOT self-reported by health.
            for k in unprobed:
                if k in {"postgresql_observation", "resource_queue_metrics"}:
                    base_p = 0.50
                elif k in {"application_logs", "timeseries_metrics"}:
                    base_p = 0.44
                elif k == "deployment_config_change":
                    base_p = 0.34
                elif k == "runtime_diagnostics":
                    base_p = 0.32
                else:
                    base_p = 0.20
                svc_belief[k] = min(0.95, base_p * neg_boost)
        beliefs[svc] = svc_belief
    return beliefs, unresolved


def _binary_entropy(p: float) -> float:
    p = max(1e-9, min(1.0 - 1e-9, p))
    return -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))


def compute_causal_posterior(
    records: Sequence[OperationalEvidenceRecord],
    report: InvestigationReport,
    *,
    now: datetime | None = None,
    sparsity_penalty: float = 0.85,
    max_alternatives: int = 5,
) -> dict[str, Any]:
    """Compute model-relative sparse root-set posterior and counterfactual ablation checks.

    NOT a globally calibrated probability: ranks candidate explanatory root sets using
    observed local fault strength, downstream reachability explaining-away, and a sparsity
    prior so competing explanations remain explicit for operator review.
    """
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    adj: dict[str, set[str]] = {}
    for caller, dep in report.dependency_edges:
        adj.setdefault(caller, set()).add(dep)
    # The model-relative report must use the same current health heads as
    # the investigation, not every earlier failure still within its TTL.
    admission = classify_evidence_records(records, ref_now)
    classified = admission.classified
    conflicting_ids = admission.conflicting_ids
    by_service: dict[str, list[OperationalEvidenceRecord]] = {}
    for rec, state in classified:
        if rec.source_kind != "service_health" or rec.evidence_id in conflicting_ids:
            continue
        if state == "FRESH":
            by_service.setdefault(rec.target_service, []).append(rec)
        elif state in {"MISSING", "UNAVAILABLE"}:
            # A later failed poll on this stream is a current-state barrier,
            # not healthy or degraded evidence in its own right.
            try:
                valid_clock = (
                    rec.observed_at <= rec.ingested_at
                    and timedelta(seconds=-5) <= ref_now-rec.observed_at
                    <= timedelta(seconds=rec.freshness_window_seconds)
                )
            except (TypeError, ValueError, OverflowError):
                valid_clock = False
            if valid_clock:
                by_service.setdefault(rec.target_service, []).append(rec)
    degraded = []
    for service, rows in sorted(by_service.items()):
        heads, _, _ = _current_health_observations(rows, ref_now)
        if any(_health_outcome(rec, ref_now) in {"DEGRADED", "UNREACHABLE"} for rec in heads):
            degraded.append(service)
    root_hyps = [h for h in report.hypotheses if h.role in {"ROOT_CAUSE", "SYMPTOM"}]
    cand_services = sorted({h.service for h in root_hyps})
    local_strength = {h.service: h.ordinal_score for h in root_hyps}
    closures = {s: _reachable_downstream(adj, s) for s in degraded}
    explained_by = {
        r: {s for s in degraded if s == r or r in closures.get(s, ())}
        for r in cand_services
    }

    # Build bounded candidate root subsets (size 0..min(3, len(cand_services))) from top candidates.
    top_cands = sorted(cand_services, key=lambda s: (-local_strength.get(s, 0.0), s))[:6]
    subsets: list[tuple[str, ...]] = [()]
    for i, a in enumerate(top_cands):
        subsets.append((a,))
        for j in range(i + 1, len(top_cands)):
            subsets.append((a, top_cands[j]))
            for k in range(j + 1, len(top_cands)):
                if len(subsets) < 64:
                    subsets.append((a, top_cands[j], top_cands[k]))

    scored: list[tuple[float, tuple[str, ...], int]] = []
    deg_set = set(degraded)
    for sub in subsets:
        covered: set[str] = set()
        evidence_gain = 0.0
        for s in sub:
            covered.update(explained_by.get(s, ()))
            evidence_gain += min(6.0, local_strength.get(s, 0.0)) * 0.45
        unexplained = len(deg_set - covered)
        log_score = evidence_gain + 1.8 * len(covered & deg_set) - 2.2 * unexplained - sparsity_penalty * len(sub)
        scored.append((log_score, sub, unexplained))

    scored.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    top = scored[:max_alternatives]
    max_s = top[0][0] if top else 0.0
    weights = [math.exp(max(-40.0, s - max_s)) for s, _, _ in top]
    norm = sum(weights) or 1.0
    competing = [
        {
            "root_services": list(sub),
            "root_count": len(sub),
            "unexplained_degraded_count": unexp,
            "log_score": round(sc, 4),
            "relative_weight": round(wt / norm, 4),
        }
        for (sc, sub, unexp), wt in zip(top, weights, strict=True)
    ]

    # Counterfactual ablation do(r = healthy): how many degraded nodes lose their explanation?
    selected_roots = [rc["service"] for rc in report.root_causes]
    cf_checks = []
    for r in selected_roots:
        others_cov: set[str] = set()
        for o in selected_roots:
            if o != r:
                others_cov.update(explained_by.get(o, ()))
        uniquely_explained = sorted((explained_by.get(r, set()) & deg_set) - others_cov)
        cf_checks.append({
            "intervention": f"do({r}=healthy)",
            "uniquely_explained_services": uniquely_explained,
            "necessity_count": len(uniquely_explained),
        })

    return {
        "score_kind": "model_relative_posterior_not_globally_calibrated",
        "root_count_estimate": len(selected_roots),
        "min_explanatory_root_set": list(top[0][1]) if top else [],
        "competing_root_sets": competing,
        "counterfactual_checks": cf_checks,
        "degraded_observed_count": len(degraded),
    }


def compute_investigation_receipt(
    report: InvestigationReport,
    records: Sequence[OperationalEvidenceRecord],
    *,
    engine_version: str = "causal-engine-g8-v1",
) -> dict[str, Any]:
    """Produce an independently verifiable SHA-256 receipt binding inputs to diagnosis."""
    evidence_refs = sorted(
        {
            (r.evidence_id, r.source_kind, r.target_service, r.sha256)
            for r in records
            if _valid_citation_scope(r)
        }
    )
    body = {
        "engine_version": engine_version,
        "decision": report.decision,
        "root_causes": [
            {
                "service": rc["service"],
                "fault_class": rc["fault_class"],
                "supporting_evidence_ids": sorted(rc["supporting_evidence_ids"]),
            }
            for rc in sorted(report.root_causes, key=lambda x: (x["service"], x["fault_class"]))
        ],
        "abstention_reasons": list(report.abstention_reasons),
        "dependency_edges": [list(e) for e in report.dependency_edges],
        "evidence_roster": [list(item) for item in evidence_refs],
        "auto_execute": False,
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return {
        "engine_version": engine_version,
        "receipt_sha256": hashlib.sha256(canonical).hexdigest(),
        "evidence_count": len(evidence_refs),
        "decision": report.decision,
        "auto_execute": False,
    }


def _has_corroborated_non_generic_root(rc: dict[str, Any], records: Sequence[OperationalEvidenceRecord]) -> bool:
    fault = rc.get("fault_class")
    if fault == "application_failure":
        return False
    if fault == "dependency_unavailable":
        return True
    needed = _DIRECT_MECHANISM_KINDS.get(str(fault))
    if not needed:
        return False
    sup = set(rc.get("supporting_evidence_ids") or ())
    return any(r.evidence_id in sup and r.source_kind in needed for r in records)


def _should_stop_adaptive(
    interim: InvestigationReport,
    collected: Sequence[OperationalEvidenceRecord],
    ref_now: datetime,
    available_kinds: set[EvidenceSourceKind],
    probed_kinds: set[EvidenceSourceKind],
) -> bool:
    """Stop only on clean health, fatal integrity/conflict, or zero unresolved degraded services."""
    fatal = {
        "ALL_EVIDENCE_STALE",
        "CORRUPTED_EVIDENCE_DIGEST",
        "CONFLICTING_EVIDENCE_IDENTITY",
        "CONFLICTING_DIRECT_MEASUREMENTS",
    }
    if fatal.intersection(interim.abstention_reasons):
        return True
    deps_done = "service_dependencies" in probed_kinds or "service_dependencies" not in available_kinds
    if not deps_done:
        return False
    if (
        "UNOBSERVED_SHARED_DEPENDENCY" in interim.abstention_reasons
        and not health_witnesses(collected, ref_now).intersection(available_kinds - probed_kinds)
    ):
        return True
    _, unresolved = _degraded_service_uncertainty(collected, ref_now, available_kinds, probed_kinds)
    # If every observed DEGRADED service has a direct non-generic witness (and no pending hints),
    # OR an unreachable root explains >=2 degraded generic callers with zero pending hints, stop!
    if not unresolved:
        return True
    if (
        interim.decision == "RECOMMEND_RECOVERY"
        and all(_has_corroborated_non_generic_root(rc, collected) for rc in interim.root_causes)
        and len(interim.root_causes) == 1
        and interim.root_causes[0]["fault_class"] == "dependency_unavailable"
        and not health_witnesses(collected, ref_now).intersection(available_kinds - probed_kinds)
        and len(unresolved) >= 2
    ):
        root_svc = interim.root_causes[0]["service"]
        # Stop on a genuine shared-outage fan-in fork (>=2 independent degraded callers
        # directly pointing to the single unreachable root with zero hints and no edge
        # between them), never on a cascade where a mediator has an active caller.
        direct_callers_degraded = {
            caller for caller, dep in interim.dependency_edges
            if dep == root_svc and caller in unresolved
        }
        independent_siblings = not any(
            a in direct_callers_degraded and b in direct_callers_degraded
            for a, b in interim.dependency_edges
        )
        if independent_siblings and len(direct_callers_degraded) >= 2 and direct_callers_degraded.issuperset(unresolved):
            return True
    return False


def _contingent_belief_dp(
    cands: list[EvidenceSourceKind],
    unresolved: list[str],
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
    prior_boost: dict[EvidenceSourceKind, float],
    cost_map: dict[EvidenceSourceKind, int],
    rem_probes: int,
    rem_cost: int,
) -> tuple[EvidenceSourceKind | None, float]:
    """Exact observation-contingent finite-horizon Bellman DP over remaining feasible probes.

    Models mutually exclusive unresolved mechanisms across degraded services:
    - Observing probe `k` on an unresolved service hits with probability p_k (resolving it),
      or misses with probability (1 - p_k) (leaving the service unresolved with reduced budget
      AND eliminating `k` from future options).
    - Guarantees zero budget violations under arbitrary heterogeneous probe costs and prevents
      cheaper low-prior probes from stranding high-prior expensive probes!
    """
    if rem_probes <= 0 or rem_cost <= 0 or not cands or not unresolved:
        return None, 0.0
    k_list = cands[:6]
    costs = [max(1, int(cost_map.get(k, PROBE_COSTS.get(k, 2)))) for k in k_list]
    # Per-probe probability of hitting >= 1 unresolved service (capped < 1).
    hit_ps = []
    for k in k_list:
        miss = 1.0
        for svc in unresolved:
            p = min(0.95, beliefs.get(svc, {}).get(k, 0.05) + prior_boost.get(k, 0.0))
            miss *= (1.0 - p)
        hit_ps.append(1.0 - miss)
    memo: dict[tuple[int, int, int, int], float] = {}

    def _val(avail_mask: int, u_left: int, rp: int, rc: int) -> float:
        if u_left <= 0 or rp <= 0 or rc <= 0 or avail_mask == 0:
            return 0.0
        key = (avail_mask, u_left, rp, rc)
        if key in memo:
            return memo[key]
        best_v = 0.0
        for i in range(len(k_list)):
            bit = 1 << i
            if not (avail_mask & bit) or costs[i] > rc:
                continue
            pk = hit_ps[i]
            nxt = avail_mask ^ bit
            # Hit branch resolves ~1 service; miss branch retains u_left services.
            exp_v = pk * (1.0 + _val(nxt, u_left - 1, rp - 1, rc - costs[i])) + (1.0 - pk) * _val(nxt, u_left, rp - 1, rc - costs[i])
            if exp_v > best_v:
                best_v = exp_v
        memo[key] = best_v
        return best_v

    full_mask = (1 << len(k_list)) - 1
    best_idx = -1
    best_tuple = (-1.0, -1.0, -1, "")
    for i in range(len(k_list)):
        if costs[i] > rem_cost:
            continue
        pk = hit_ps[i]
        nxt = full_mask ^ (1 << i)
        u_n = len(unresolved)
        ev = pk * (1.0 + _val(nxt, u_n - 1, rem_probes - 1, rem_cost - costs[i])) + (1.0 - pk) * _val(nxt, u_n, rem_probes - 1, rem_cost - costs[i])
        tup = (round(ev, 5), round(pk, 4), -costs[i], k_list[i])
        if tup > best_tuple:
            best_tuple = tup
            best_idx = i
    if best_idx < 0:
        return None, 0.0
    return k_list[best_idx], best_tuple[0]


def validate_probe_budget_and_costs(
    *,
    max_probes: Any,
    max_cost_units: Any,
    probe_costs: Any,
) -> dict[EvidenceSourceKind, int]:
    """Validate probe limits and tariffs strictly before reading any evidence.

    Rejects booleans, floats, NaN/Inf, negatives, zero prices, non-mappings, and malformed keys.
    Returns a frozen positive-integer cost map merged with `PROBE_COSTS` defaults for unspecified
    kinds (never allowing coercion to turn observations free or replenish budgets).
    """
    if any(type(limit) is not int or limit < 0 for limit in (max_probes, max_cost_units)):
        raise ValueError("probe and cost limits must be nonnegative integers")
    if probe_costs is None:
        return dict(PROBE_COSTS)
    if not isinstance(probe_costs, dict):
        raise ValueError("probe prices must be a dict mapping probe kinds to positive integers")
    cost_map: dict[EvidenceSourceKind, int] = dict(PROBE_COSTS)
    for kind, price in probe_costs.items():
        if not isinstance(kind, str) or not kind:
            raise ValueError("probe kinds in probe_costs must be non-empty strings")
        if type(price) is not int or price <= 0:
            raise ValueError("probe prices must be positive integers")
        cost_map[kind] = price  # type: ignore[index]
    return cost_map


def run_bayesian_investigation(
    *,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    max_probes: int = 4,
    max_cost_units: int = 8,
    tenant_id: str = "eval-tenant",
    service_archetype: str = "generic",
    memory_priors: Sequence[ValidatedExperiencePrior] = (),
    now: datetime | None = None,
    onset_time: datetime | None = None,
    calibrator: Callable[[float], float] | None = None,
    allow_early_stop: bool = True,
    detect_latent_confounders: bool = True,
    probe_costs: dict[EvidenceSourceKind, int] | None = None,
) -> dict[str, Any]:
    """Sequential Bayesian Value-of-Information (VOI) adaptive evidence investigator.

    Strictly read-only and budget-matched. Never peeks at unrequested probe lists' contents.
    Supports custom unfamiliar `probe_costs` and emits an explicit `stopping_certificate`.
    """
    cost_map = validate_probe_budget_and_costs(
        max_probes=max_probes,
        max_cost_units=max_cost_units,
        probe_costs=probe_costs,
    )
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    available_kinds = set(available_probes)
    collected: list[OperationalEvidenceRecord] = []
    probed_kinds: list[EvidenceSourceKind] = []
    probed_set: set[EvidenceSourceKind] = set()
    probes_used = 0
    cost_used = 0
    selection_trace: list[dict[str, Any]] = []
    stop_kind = "BUDGET_EXHAUSTED"
    stop_reason = "probe_or_cost_budget_reached"

    eligible_priors = [
        p for p in memory_priors
        if p.is_eligible(tenant_id=tenant_id, now=ref_now) and p.service_archetype == service_archetype
    ]
    rejected_prior_ids = [p.memory_id for p in memory_priors if p not in eligible_priors]
    prior_boost: dict[EvidenceSourceKind, float] = {}
    for p in eligible_priors:
        for pk in p.recommended_first_probes:
            prior_boost[pk] = min(0.20, prior_boost.get(pk, 0.0) + 0.12)

    def _exec(kind: EvidenceSourceKind, eig: float, reason: str) -> bool:
        nonlocal probes_used, cost_used
        cost = int(cost_map.get(kind, PROBE_COSTS.get(kind, 2)))
        if kind not in available_kinds or kind in probed_set or probes_used >= max_probes or cost_used + cost > max_cost_units:
            return False
        probed_kinds.append(kind)
        probed_set.add(kind)
        probes_used += 1
        cost_used += cost
        collected.extend(available_probes.get(kind, []))
        selection_trace.append({"kind": kind, "cost": cost, "eig": round(eig, 4), "reason": reason})
        return True

    # Step 1: Observe service health (cost 1). Healthy fleet resolves in 1 call!
    if "service_health" in available_kinds:
        _exec("service_health", 1.0, "initial_health_triage")
    interim = analyze_operational_evidence(
        collected, now=ref_now, onset_time=onset_time, calibrator=calibrator,
        detect_latent_confounders=detect_latent_confounders,
    )
    all_healthy = (
        allow_early_stop
        and interim.decision == "NO_FAULT_CONFIRMED"
        and interim.evidence_summary["fresh_valid"] > 0
        and interim.evidence_summary["stale"] == 0
        and interim.evidence_summary["unavailable"] == 0
    )

    if all_healthy:
        stop_kind = "ALL_HEALTHY"
        stop_reason = "fresh_health_clean_zero_degradation"
    else:
        # Step 2: Observe dependency graph (cost 1) before attributing cascades or shared roots.
        if (
            "service_dependencies" in available_kinds
            and not ({"ALL_EVIDENCE_STALE", "CORRUPTED_EVIDENCE_DIGEST"} & set(interim.abstention_reasons))
        ):
            _exec("service_dependencies", 0.95, "topology_disambiguation")
            interim = analyze_operational_evidence(
                collected, now=ref_now, onset_time=onset_time, calibrator=calibrator,
                detect_latent_confounders=detect_latent_confounders,
            )

        # Step 3: Sequential VOI / Expected Information Gain per unit cost loop.
        while probes_used < max_probes and cost_used < max_cost_units:
            if allow_early_stop and _should_stop_adaptive(interim, collected, ref_now, available_kinds, probed_set):
                fatal = {"ALL_EVIDENCE_STALE", "CORRUPTED_EVIDENCE_DIGEST", "CONFLICTING_EVIDENCE_IDENTITY", "CONFLICTING_DIRECT_MEASUREMENTS"}
                if fatal.intersection(interim.abstention_reasons):
                    stop_kind = "FATAL_INTEGRITY_CONFLICT"
                    stop_reason = ",".join(sorted(fatal.intersection(interim.abstention_reasons)))
                elif "UNOBSERVED_SHARED_DEPENDENCY" in interim.abstention_reasons:
                    stop_kind = "SHARED_DEPENDENCY_UNRESOLVED"
                    stop_reason = "unobserved_shared_dependency_no_pending_hint"
                else:
                    stop_kind = "ALL_ROOTS_CORROBORATED"
                    stop_reason = "no_unresolved_degraded_services_remaining"
                break
            beliefs, unresolved = _degraded_service_uncertainty(collected, ref_now, available_kinds, probed_set)
            affordable = [
                k for k in _WITNESS_FOR_MECHANISM_KIND
                if k in available_kinds and k not in probed_set and cost_used + int(cost_map.get(k, PROBE_COSTS.get(k, 2))) <= max_cost_units
            ]
            if not affordable:
                stop_kind = "NO_AFFORDABLE_DISCRIMINATOR"
                stop_reason = "remaining_probes_exceed_cost_or_unavailable"
                break
            if not unresolved and not allow_early_stop:
                best_k = min(affordable, key=lambda k: (int(cost_map.get(k, PROBE_COSTS.get(k, 2))), k))
                _exec(best_k, 0.0, "nonstop_exhaust")
            else:
                best_k = affordable[0]
                best_key = (-1, -1.0, -1.0, -1.0, 0, "")
                use_ratio = probe_costs is not None
                if use_ratio:
                    # First honor explicit uncorroborated health hints (highest posterior >= 0.80),
                    # choosing among hinted affordable probes via observation-contingent DP!
                    hinted_aff = [
                        k for k in affordable
                        if max((beliefs.get(svc, {}).get(k, 0.0) for svc in unresolved), default=0.0) >= 0.80
                    ]
                    dp_pool = hinted_aff if hinted_aff else affordable
                    chosen_dp, dp_val = _contingent_belief_dp(
                        dp_pool, unresolved, beliefs, prior_boost, cost_map,
                        max_probes - probes_used, max_cost_units - cost_used,
                    )
                    if chosen_dp is not None:
                        _exec(chosen_dp, dp_val, "contingent_belief_dp_voi")
                    else:
                        break
                else:
                    for k in affordable:
                        no_fire = 1.0
                        exp_resolved = 0.0
                        max_p = 0.0
                        for svc in unresolved:
                            p = min(0.95, beliefs.get(svc, {}).get(k, 0.05) + prior_boost.get(k, 0.0))
                            no_fire *= (1.0 - p)
                            exp_resolved += p
                            if p > max_p:
                                max_p = p
                        q_fire = 1.0 - no_fire
                        eig = _binary_entropy(q_fire) + 1.25 * exp_resolved
                        c_k = max(1, int(cost_map.get(k, PROBE_COSTS.get(k, 2))))
                        key = (
                            0,
                            round(max_p, 4),
                            round(eig, 4),
                            round(eig, 4),
                            -c_k,
                            k,
                        )
                        if key > best_key:
                            best_key = key
                            best_k = k
                    _exec(best_k, best_key[3], "bayesian_voi")
            interim = analyze_operational_evidence(
                collected, now=ref_now, onset_time=onset_time, calibrator=calibrator,
                detect_latent_confounders=detect_latent_confounders,
            )

    final_report = analyze_operational_evidence(
        collected, now=ref_now, onset_time=onset_time, calibrator=calibrator,
        detect_latent_confounders=detect_latent_confounders,
    )
    _, final_unresolved = _degraded_service_uncertainty(collected, ref_now, available_kinds, probed_set)
    exhaustive_cost = sum(int(cost_map.get(k, PROBE_COSTS.get(k, 2))) for k in available_kinds)
    rem_affordable = sorted(
        k for k in available_kinds - probed_set
        if cost_used + int(cost_map.get(k, PROBE_COSTS.get(k, 2))) <= max_cost_units and probes_used < max_probes
    )
    stopping_certificate = {
        "certificate_kind": stop_kind,
        "reason": stop_reason,
        "unresolved_services": final_unresolved,
        "affordable_unprobed_kinds": rem_affordable,
        "cost_used": cost_used,
        "cost_budget": max_cost_units,
        "cost_saved_vs_exhaustive": max(0, exhaustive_cost - cost_used),
        "probes_used": probes_used,
        "probe_budget": max_probes,
    }
    memory_overridden = False
    if eligible_priors and final_report.root_causes:
        prior_faults = {p.fault_class for p in eligible_priors}
        observed_faults = {rc["fault_class"] for rc in final_report.root_causes}
        memory_overridden = not bool(prior_faults & observed_faults)

    return {
        "strategy": "BAYESIAN_VOI" if allow_early_stop else "BAYESIAN_VOI_NONSTOP",
        "report": final_report,
        "posterior": compute_causal_posterior(collected, final_report, now=ref_now),
        "receipt": compute_investigation_receipt(final_report, collected),
        "stopping_certificate": stopping_certificate,
        "probes_used": probes_used,
        "probe_cost_units": cost_used,
        "probed_kinds": probed_kinds,
        "selection_trace": selection_trace,
        "eligible_memory_ids": [p.memory_id for p in eligible_priors],
        "rejected_memory_ids": rejected_prior_ids,
        "memory_overridden_by_fresh_evidence": memory_overridden,
    }


def run_evidence_driven_investigation(
    *,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    strategy: InvestigationStrategy,
    max_probes: int = 4,
    max_cost_units: int = 8,
    tenant_id: str = "eval-tenant",
    service_archetype: str = "generic",
    memory_priors: Sequence[ValidatedExperiencePrior] = (),
    now: datetime | None = None,
    onset_time: datetime | None = None,
    calibrator: Callable[[float], float] | None = None,
) -> dict[str, Any]:
    """Run equal-budget probe selection comparing Fixed Runbook, Adaptive, and Adaptive+Memory."""
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    collected: list[OperationalEvidenceRecord] = []
    probed_kinds: list[EvidenceSourceKind] = []
    probes_used = 0
    cost_used = 0

    # Filter memory priors strictly: tenant scope, consent, outcome verified, unexpired, not revoked/disputed, archetype match.
    eligible_priors: list[ValidatedExperiencePrior] = []
    rejected_prior_ids: list[str] = []
    if strategy == "ADAPTIVE_WITH_MEMORY":
        for prior in memory_priors:
            if prior.is_eligible(tenant_id=tenant_id, now=ref_now) and prior.service_archetype == service_archetype:
                eligible_priors.append(prior)
            else:
                rejected_prior_ids.append(prior.memory_id)

    def _execute_probe(kind: EvidenceSourceKind) -> bool:
        nonlocal probes_used, cost_used
        cost = PROBE_COSTS[kind]
        if probes_used >= max_probes or cost_used + cost > max_cost_units or kind in probed_kinds:
            return False
        probed_kinds.append(kind)
        probes_used += 1
        cost_used += cost
        recs = available_probes.get(kind, [])
        collected.extend(recs)
        return True

    if strategy == "FIXED_RUNBOOK":
        for kind in FIXED_PROBE_ORDER:
            if not _execute_probe(kind):
                continue
            if probes_used >= max_probes or cost_used >= max_cost_units:
                break
    else:
        # Evidence-driven adaptive loop (with optional validated experience prior for Arm C).
        # Step 1: Always verify service health first (low cost=1; detects healthy targets in 1 probe!).
        _execute_probe("service_health")
        interim = analyze_operational_evidence(collected, now=ref_now, onset_time=onset_time, calibrator=calibrator)

        # If all observed services are cleanly healthy with zero degraded signals, stop immediately!
        all_healthy = (
            interim.decision == "NO_FAULT_CONFIRMED"
            and interim.evidence_summary["fresh_valid"] > 0
            and interim.evidence_summary["stale"] == 0
        )
        if not all_healthy:
            # Build prioritized queue of high-value discriminating probes.
            queue: list[EvidenceSourceKind] = []
            # If valid memory priors exist for this unseen related archetype, test their discriminating probe first!
            for prior in eligible_priors:
                for pkind in prior.recommended_first_probes:
                    if pkind not in queue and pkind not in probed_kinds:
                        queue.append(pkind)

            # Inspect health clues to select high-information next probes dynamically.
            witnesses = health_witnesses(collected, ref_now).intersection(available_probes)
            for check in ("resource_queue_metrics", "deployment_config_change",
                          "postgresql_observation", "service_dependencies"):
                if check in witnesses and check not in queue:
                    queue.insert(0, check)

            # General fallback priority order: cheap structural clues -> DB/resources -> config -> logs/metrics/traces/runtime.
            for fallback in (
                "service_dependencies",
                "postgresql_observation",
                "resource_queue_metrics",
                "deployment_config_change",
                "application_logs",
                "timeseries_metrics",
                "distributed_traces",
                "runtime_diagnostics",
            ):
                if fallback not in queue and fallback not in probed_kinds:
                    queue.append(fallback)

            for kind in queue:
                if probes_used >= max_probes or cost_used >= max_cost_units:
                    break
                if kind not in available_probes:
                    continue
                if not _execute_probe(kind):
                    continue
                interim = analyze_operational_evidence(collected, now=ref_now, onset_time=onset_time, calibrator=calibrator)
                if _should_stop_adaptive(interim, collected, ref_now, set(available_probes), set(probed_kinds)):
                    break

    final_report = analyze_operational_evidence(collected, now=ref_now, onset_time=onset_time, calibrator=calibrator)
    memory_overridden = False
    if eligible_priors and final_report.root_causes:
        prior_faults = {p.fault_class for p in eligible_priors}
        observed_faults = {rc["fault_class"] for rc in final_report.root_causes}
        memory_overridden = not bool(prior_faults & observed_faults)

    return {
        "strategy": strategy,
        "report": final_report,
        "probes_used": probes_used,
        "probe_cost_units": cost_used,
        "probed_kinds": probed_kinds,
        "eligible_memory_ids": [p.memory_id for p in eligible_priors],
        "rejected_memory_ids": rejected_prior_ids,
        "memory_overridden_by_fresh_evidence": memory_overridden,
    }


def run_unified_investigation(
    *,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    tenant_id: str,
    incident_id: str,
    domain: Literal["generic", "banking", "telecom"] = "generic",
    max_probes: int = 4,
    max_cost_units: int = 8,
    batched_snapshot_kinds: tuple[EvidenceSourceKind, ...] = (),
    confidence_calibrator: Any = None,
    memory_priors: Sequence[ValidatedExperiencePrior] = (),
    service_archetype: str = "generic",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Genesis IX unified end-to-end read-only intelligence pipeline.

    Telemetry -> validated evidence -> adaptive Bayesian VOI acquisition ->
    latent common-cause classification -> domain invariant reasoning ->
    calibrated uncertainty (fail-closed) -> dependency-ordered recovery plan ->
    tamper-evident receipt. Never auto-executes or promotes policy.
    """
    from backend.investigator.calibration import safe_calibrated_confidence
    from backend.investigator.domain_models import evaluate_banking_domain, evaluate_telecom_domain
    from backend.investigator.latent_discovery import classify_common_cause_structure
    from backend.investigator.recovery_planner import build_recovery_plan

    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    if batched_snapshot_kinds:
        cost_map = validate_probe_budget_and_costs(
            max_probes=max_probes,
            max_cost_units=max_cost_units,
            probe_costs=None,
        )
        # Cost-honest batched snapshot: charges exact sum of every included probe cost (zero free probes!).
        batch = [k for k in dict.fromkeys(batched_snapshot_kinds) if k in available_probes]
        if any(k not in cost_map for k in batch):
            raise ValueError("unknown probe kind in batched_snapshot_kinds")
        batch_cost = sum(cost_map[k] for k in batch)
        if len(batch) > max_probes or batch_cost > max_cost_units:
            raise ValueError("batched_snapshot_kinds exceeds declared probe/cost budget")
        collected = [r for k in batch for r in available_probes[k]]
        report = analyze_operational_evidence(collected, now=ref_now, detect_latent_confounders=True)
        bayesian = {
            "strategy": "COST_HONEST_BATCHED_SNAPSHOT",
            "report": report,
            "posterior": compute_causal_posterior(collected, report, now=ref_now),
            "receipt": compute_investigation_receipt(report, collected),
            "probes_used": len(batch),
            "probe_cost_units": batch_cost,
            "probed_kinds": batch,
            "eligible_memory_ids": [],
            "rejected_memory_ids": [],
            "memory_overridden_by_fresh_evidence": False,
        }
    else:
        bayesian = run_bayesian_investigation(
            available_probes=available_probes,
            max_probes=max_probes,
            max_cost_units=max_cost_units,
            tenant_id=tenant_id,
            service_archetype=service_archetype,
            memory_priors=memory_priors,
            now=ref_now,
        )
        collected = [r for k in bayesian["probed_kinds"] for r in available_probes.get(k, ())]
        report = bayesian["report"]

    # Hidden common-cause structure classification.
    typed_roots = {
        rc["service"]: rc["fault_class"]
        for rc in report.root_causes
        if rc["fault_class"] != "application_failure"
    }
    # Hidden common-cause structure classification using only non-conflicting
    # scoped records and current health heads (matching analyze_operational_evidence),
    # so recovered or contradictory samples never appear as both degraded and healthy.
    admission = classify_evidence_records(collected, ref_now)
    scoped_classified = admission.classified
    conflicting_ids = admission.conflicting_ids
    health_by_service: dict[str, list[OperationalEvidenceRecord]] = {}
    unavail_svcs: set[str] = set()
    for r, state in scoped_classified:
        if r.evidence_id in conflicting_ids or r.source_kind != "service_health":
            continue
        if state == "FRESH":
            health_by_service.setdefault(r.target_service, []).append(r)
        elif state in {"UNAVAILABLE", "MISSING"}:
            unavail_svcs.add(r.target_service)
    degraded_svcs_set: set[str] = set()
    healthy_svcs: set[str] = set()
    for svc, rows in sorted(health_by_service.items()):
        heads, _, _ = _current_health_observations(rows, ref_now)
        states = {_health_outcome(h, ref_now) for h in heads}
        if states & {"DEGRADED", "UNREACHABLE"}:
            degraded_svcs_set.add(svc)
        elif states == {"HEALTHY"}:
            healthy_svcs.add(svc)
    degraded_svcs = sorted(degraded_svcs_set)
    common_cause = classify_common_cause_structure(
        degraded_services=degraded_svcs,
        typed_local_faults=typed_roots,
        healthy_services=healthy_svcs,
        dependency_edges=[tuple(e) for e in report.dependency_edges],
        unavailable_services=unavail_svcs,
    )

    domain_analysis: dict[str, Any] | None = None
    if domain == "banking":
        domain_analysis = evaluate_banking_domain(collected, now=ref_now)
    elif domain == "telecom":
        domain_analysis = evaluate_telecom_domain(collected, now=ref_now)

    # Fail-closed calibrated confidence (never invents probabilities without a qualified calibrator).
    summary = report.evidence_summary
    top_score = max((rc["ordinal_score"] for rc in report.root_causes), default=0.0)
    confidence = safe_calibrated_confidence(
        top_score,
        confidence_calibrator,
        has_missing_primary=bool(summary.get("missing", 0) or summary.get("unavailable", 0)),
        has_stale=bool(summary.get("stale", 0)),
        has_contradiction="CONFLICTING_DIRECT_MEASUREMENTS" in report.abstention_reasons,
        has_corrupted=bool(summary.get("corrupted", 0)),
    )
    recovery_plan = build_recovery_plan(report, tenant_id=tenant_id, incident_id=incident_id)
    return {
        **bayesian,
        "common_cause_structure": common_cause,
        "domain_analysis": domain_analysis,
        "calibrated_confidence": confidence,
        "recovery_plan": recovery_plan,
        "promotion_eligible": False,
        "auto_execute": False,
    }
