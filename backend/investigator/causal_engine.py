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

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from numbers import Real
from typing import Any, Literal

from backend.investigator.evidence_model import (
    EVIDENCE_SOURCE_KINDS,
    EvidenceSourceKind,
    FreshnessState,
    OperationalEvidenceRecord,
    named_dependency_edges,
)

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

RECOVERY_TEMPLATES: dict[str, dict[str, Any]] = {
    "application_failure": {
        "action_objective": "Inspect application error traces and perform controlled restart or rollback of degraded service",
        "required_authorization": "Human operator approval (distinct reviewer required before mutation)",
        "rollback_plan": "Restore previous known-good container/process release and verify error budget",
        "postcondition_checks": [
            "Independent HTTP /health and /health/ready return 200 across stability window",
            "Application ERROR log ratio drops below 1% on fresh traffic",
        ],
    },
    "dependency_unavailable": {
        "action_objective": "Restore unavailable downstream dependency process/endpoint and validate upstream circuit recovery",
        "required_authorization": "Human operator approval for affected dependency service",
        "rollback_plan": "Maintain fail-closed degradation on callers; do not bypass auth/isolation checks",
        "postcondition_checks": [
            "Downstream dependency /health returns 200 independently",
            "Upstream caller /health/ready and error rate recover over stability window",
        ],
    },
    "configuration_mismatch": {
        "action_objective": "Reconcile drifted or mismatched runtime configuration back to pinned valid revision",
        "required_authorization": "Human operator and configuration owner approval with exact diff review",
        "rollback_plan": "Retain signed pre-change configuration snapshot for immediate revert",
        "postcondition_checks": [
            "Observed runtime config/version matches pinned revision",
            "Service /health/ready == 200 with zero config-error logs over stability window",
        ],
    },
    "resource_pressure": {
        "action_objective": "Relieve CPU, memory, connection-pool, or worker-queue saturation through bounded shedding or scaling",
        "required_authorization": "Human operator approval within capacity policy bounds",
        "rollback_plan": "Revert concurrency/pool adjustments if downstream saturation increases",
        "postcondition_checks": [
            "Queue depth and pool/CPU/memory utilization drop below 75% across stability window",
            "Request latency p95 returns within baseline envelope",
        ],
    },
    "database_contention": {
        "action_objective": "Clear blocking database lock contention or rebalance connection pool without destructive data loss",
        "required_authorization": "Human operator and DBA approval with query/lock inspection",
        "rollback_plan": "Preserve transaction integrity; avoid force-restarting primary without backup verification",
        "postcondition_checks": [
            "PostgreSQL pg_stat_activity waiting lock count == 0 and ungranted pg_locks == 0",
            "Dependent service /health/ready == 200 and query latency normalizes across stability window",
        ],
    },
    "service_process_stopped": {
        "action_objective": "Review the supervisor exit record before proposing a controlled restart",
        "required_authorization": "Human operator approval before changing service state",
        "rollback_plan": "Use the existing service rollback procedure if restart fails",
        "postcondition_checks": ["Independent supervisor and service readiness agree in a fresh observation"],
    },
}

_SCHEMA_CAUSES: dict[str, FaultClass] = {"sqlite": "sqlite_schema", "postgres": "postgres_schema"}
for _cause in _SCHEMA_CAUSES.values():
    RECOVERY_TEMPLATES[_cause] = {
        "action_objective": "Review required schema and migration history with the database owner",
        "required_authorization": "Human operator and database owner approval before any schema change",
        "rollback_plan": "Require a verified backup and a revision-specific rollback before migration",
        "postcondition_checks": ["Required schema is present and independent service readiness recovers"],
    }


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
                err_text = str(body.get("error", "")).lower()
                db_field = str(body.get("database", "")).lower()
                dep_field = str(body.get("dependency", "")).lower()
                if "config" in err_text or "mismatch" in err_text:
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
    }
    log_signals: set[FaultClass] = set()
    for rec in by_kind.get("application_logs", []):
        p = rec.payload
        err_ratio = float(p.get("error_ratio", 0.0))
        err_count = int(p.get("error_count", 0))
        counts = p.get("error_categories")
        cats = [k.lower() for k, count in counts.items()
                if isinstance(k, str) and type(count) is int and 0 < count <= err_count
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
                if any(tok in cat for tok in ("config", "schema", "version", "mismatch")):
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

    # These aggregate probe snapshots have no independent-event identity;
    # different receipt/source IDs and poll times may cover the same fault.
    # Keep every citation but cap each local modality/mechanism at its
    # strongest observation, just as for health, logs and change above.
    db_strength: dict[FaultClass, float] = {}
    for rec in by_kind.get("postgresql_observation", []):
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
            if any(token in name for token in ("cpu", "mem", "queue", "pool")):
                cause: FaultClass = "resource_pressure"
            elif any(token in name for token in ("lock", "db", "query")):
                cause = "database_contention"
            else:
                continue
            mechanisms[cause] = max(mechanisms.get(cause, 0.0), min(value, shift))
        if mechanisms:
            for cause, value in mechanisms.items():
                fault_support[cause].append(rec.evidence_id)
                metric_strength[cause] = max(metric_strength.get(cause, 0.0), min(3.5, value * 0.4))
        else:
            # Unexplained degradation cannot justify a typed recovery.
            fault_support["application_failure"].append(rec.evidence_id)
            metric_strength["application_failure"] = max(
                metric_strength.get("application_failure", 0.0), min(2.5, shift * 0.3),
            )
    for fault, strength in metric_strength.items():
        fault_strength[fault] += strength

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
        "healthy_ids": healthy_ids,
        "current_healthy": latest_http_health is not None and not ambiguous_health,
        "ambiguous_health_ids": sorted({evidence_id for observed_at, evidence_id in ambiguous_health
                                        if latest_http_health is None or observed_at >= latest_http_health}),
        "superseded_health_ids": superseded_health,
        "degraded_ids": degraded_ids,
        "earliest_onset_offset": earliest_onset_offset,
        "change_witness": change_witness,
    }


def _valid_citation_scope(record: OperationalEvidenceRecord) -> bool:
    """An auditable artifact reference and a named sub-observation target."""
    return (
        isinstance(record, OperationalEvidenceRecord)
        and isinstance(record.evidence_id, str) and 0 < len(record.evidence_id) <= 256
        and record.evidence_id == record.evidence_id.strip() and record.evidence_id.isprintable()
        and isinstance(record.target_service, str) and 0 < len(record.target_service) <= 128
    )


AdmissionState = FreshnessState | Literal["INVALID_ENVELOPE"]


def _valid_evidence_envelope(record: OperationalEvidenceRecord) -> bool:
    """Integrity of payload bytes does not authenticate a malformed source envelope.

    Match the normalized builder's source/availability/freshness types and
    require an ordered aware evidence clock. This is not external provenance.
    """
    if (not isinstance(record.source_kind,str) or record.source_kind not in EVIDENCE_SOURCE_KINDS
            or not isinstance(record.source_id,str) or not 0 < len(record.source_id) <= 128
            or not isinstance(record.source_version,str) or not 0 < len(record.source_version) <= 256
            or (record.target_version is not None and
                (not isinstance(record.target_version,str) or not 0 < len(record.target_version) <= 256))
            or not isinstance(record.availability,str) or record.availability not in ("OBSERVED","MISSING","UNAVAILABLE")
            or type(record.freshness_window_seconds) is not int
            or not 1 <= record.freshness_window_seconds <= 86400
            or not isinstance(record.payload,dict)
            or not isinstance(record.observed_at,datetime) or not isinstance(record.ingested_at,datetime)):
        return False
    try:
        return (record.observed_at.tzinfo is not None and record.ingested_at.tzinfo is not None
                and record.observed_at.utcoffset() is not None and record.ingested_at.utcoffset() is not None
                and record.observed_at <= record.ingested_at)
    except (TypeError, ValueError, OverflowError):
        return False


def _conflicting_citations(
    classified: list[tuple[OperationalEvidenceRecord, AdmissionState]],
) -> set[str]:
    """Quarantine IDs that cannot uniquely identify an auditable observation.

    A persisted ops.health aggregate intentionally projects multiple services
    under the same artifact reference. Its source, version and collection
    clock are shared, but each named service has its own observed clock and
    payload. No other receipt may masquerade as a multi-target or cross-kind
    observation. This is an internal consistency check, not source authority.
    """
    groups: dict[str, list[tuple[OperationalEvidenceRecord, AdmissionState]]] = {}
    for rec, state in classified:
        groups.setdefault(rec.evidence_id, []).append((rec, state))
    conflicts: set[str] = set()
    for citation, group in groups.items():
        if len(group) == 1:
            continue
        origin = group[0][0]
        envelope = (origin.source_kind, origin.source_id, origin.source_version, origin.ingested_at)
        cells: dict[str, tuple[Any, ...]] = {}
        for rec, state in group:
            if state in {"CORRUPTED", "INVALID_ENVELOPE"} or (rec.source_kind, rec.source_id, rec.source_version, rec.ingested_at) != envelope:
                conflicts.add(citation)
                break
            observed = (rec.observed_at, rec.availability, rec.sha256, rec.freshness_window_seconds, rec.target_version)
            if rec.target_service in cells and cells[rec.target_service] != observed:
                conflicts.add(citation)
                break
            cells[rec.target_service] = observed
        if len(cells) > 1 and not (origin.source_kind == "service_health" and origin.source_id == "ops.health"):
            conflicts.add(citation)
    return conflicts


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


def analyze_operational_evidence(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime | None = None,
    onset_time: datetime | None = None,
    calibrator: Callable[[float], float] | None = None,
    runtime_diagnostics_service: str | None = None,
    require_measured_dependency_order: bool = False,
) -> InvestigationReport:
    """Investigate evidence, optionally requiring comparable sampled clocks for ancestry.

    The opt-in mode has no production selection path. It declines directional
    attribution on missing clocks rather than interpreting sample indices as seconds.
    """
    if type(require_measured_dependency_order) is not bool:
        raise ValueError("require_measured_dependency_order must be boolean")
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    valid_records: list[OperationalEvidenceRecord] = []
    stale_records: list[OperationalEvidenceRecord] = []
    corrupted_ids: list[str] = []
    missing_records: list[tuple[str, str]] = []
    unavailable_records: list[tuple[str, str]] = []
    health_barriers: dict[str, list[OperationalEvidenceRecord]] = {}

    classified: list[tuple[OperationalEvidenceRecord, AdmissionState]] = []
    invalid_identity_records = 0
    invalid_envelope_ids: list[str] = []
    for rec in records:
        if not _valid_citation_scope(rec):
            invalid_identity_records += 1
            continue
        if not _valid_evidence_envelope(rec):
            invalid_envelope_ids.append(rec.evidence_id)
            classified.append((rec,"INVALID_ENVELOPE"))
            continue
        classified.append((rec, rec.freshness(ref_now)))
    conflicting_ids = _conflicting_citations(classified)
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

    by_service: dict[str, list[OperationalEvidenceRecord]] = {s: [] for s in services}
    for rec in valid_records:
        if rec.target_service in by_service:
            by_service[rec.target_service].append(rec)

    signals = {
        svc: _infer_service_fault_signals(
            svc, by_service[svc], now=ref_now, onset_time=onset_time,
            needs_runtime_evidence=svc == runtime_diagnostics_service,
            health_barriers=health_barriers.get(svc, ()),
        )
        for svc in services
    }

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

    # Identify each service's strongest local fault signal.
    primary_local: dict[str, tuple[FaultClass, float, list[str], list[str]]] = {}
    for svc, sig in signals.items():
        ranked_faults = sorted(
            sig["fault_strength"].items(),
            key=lambda kv: (-kv[1], kv[0]),
        )
        best_fault, best_score = ranked_faults[0]
        if best_score >= 3.0:
            # Verify local counter-evidence does not completely contradict a weak single signal.
            sup = list(dict.fromkeys(sig["fault_support"][best_fault]))
            ctr = list(dict.fromkeys(sig["fault_counter"][best_fault]))
            primary_local[svc] = (best_fault, best_score, sup, ctr)

    # Dependency-aware causal classification: distinguish ROOT_CAUSE vs SYMPTOM vs CONTRIBUTING_FACTOR.
    temporal_relations: list[dict[str, Any]] = []
    # Only services with a local candidate enter the comparison. Paths may
    # still cross an unmeasured intermediate, so keep the full adjacency.
    adjacency: dict[str, set[str]] = {}
    callers_of: dict[str, set[str]] = {svc: set() for svc in services}
    for caller, dep in edges:
        adjacency.setdefault(caller, set()).add(dep)
        callers_of.setdefault(dep, set()).add(caller)
    downstream_map = {
        svc: _reachable_downstream(adjacency, svc).intersection(primary_local)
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
                    if fault_cls == "application_failure":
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
                if fault_cls == "application_failure":
                    explained_by_dep = True
                continue
            svc_off = signals[svc]["earliest_onset_offset"]
            dep_off = signals[dep]["earliest_onset_offset"]
            if svc in downstream_map[dep]:
                # A feedback cycle provides no direction by itself. Require
                # measured onset separation beyond the usual two-second tolerance.
                if svc_off is None or dep_off is None or abs(svc_off - dep_off) <= 2.0:
                    if fault_cls == primary_local[dep][0] == "application_failure":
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
            if fault_cls == "application_failure":
                explained_by_dep = True
        if explained_by_dep:
            service_roles[svc] = "SYMPTOM"
            symptom_services.add(svc)
        elif ambiguous_cycle or svc in unresolved_order:
            service_roles[svc] = "INSUFFICIENT_EVIDENCE"
        else:
            service_roles[svc] = "ROOT_CAUSE"
            root_services.add(svc)

    # Separate missing shared dependencies from multiple observed local
    # mechanisms. A fork of generic failures alone cannot distinguish them.
    for dep, callers in callers_of.items():
        if len(callers) < 2 or dep in primary_local or signals[dep]["current_healthy"]:
            continue
        affected = sorted(s for s in callers if s in root_services and primary_local[s][0] == "application_failure")
        if len(affected) < 2:
            continue
        temporal_relations.append({
            "relation": "UNRESOLVED_SHARED_DEPENDENCY", "dependency": dep, "affected_callers": affected,
            "request": "service_health", "supporting_evidence_ids": sorted({
                ref for s in affected for ref in (*primary_local[s][2], *edge_sources[(s, dep)])
            }),
        })
        if "UNOBSERVED_SHARED_DEPENDENCY" not in abstention_reasons:
            abstention_reasons.append("UNOBSERVED_SHARED_DEPENDENCY")
        for svc in affected:
            service_roles[svc] = "INSUFFICIENT_EVIDENCE"

    # Opposite current measurements of the same mechanism need a fresh
    # witness. Generic healthy logs or an unrelated probe do not veto it.
    direct = {"resource_pressure": "resource_queue_metrics", "database_contention": "postgresql_observation",
              "configuration_mismatch": "deployment_config_change"}
    for svc in sorted(root_services):
        fault, _, support, counter = primary_local[svc]
        if counter and fault in direct:
            refs = {r.evidence_id for r in by_service[svc] if r.source_kind == direct[fault]}
            if refs.intersection(support) and refs.intersection(counter):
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
            if witness is not None and primary_fault == "configuration_mismatch":
                temporal_relations.append({
                    "relation": "CHANGE_PRECEDED_DEGRADATION",
                    "service": svc,
                    "changed_at": witness[0].isoformat(),
                    "evidence_id": witness[1],
                })
                precedence = "change_preceded_degradation"
            elif corroborating_callers and role == "ROOT_CAUSE":
                precedence = "downstream_onset_corroborated_by_callers"
            elif role == "SYMPTOM":
                precedence = "explained_by_downstream_dependency"
            elif role == "INSUFFICIENT_EVIDENCE":
                if svc in root_services:
                    precedence = ("unobserved_shared_dependency" if primary_fault == "application_failure"
                                  else "conflicting_direct_measurements")
                else:
                    precedence = ("unresolved_measured_dependency_order" if svc in unresolved_order
                                  else "unresolved_dependency_cycle")
            else:
                precedence = "local_primary_observation"

            cal_prob = calibrated_ordinal(final_score)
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
                    (f"Check the shared dependency before attributing a local failure to {svc}."
                     if precedence == "unobserved_shared_dependency" else
                     f"Resolve opposing primary measurements of {primary_fault} on {svc}."
                     if precedence == "conflicting_direct_measurements" else
                     f"Available observations do not resolve dependency order for {svc}."
                     if svc in unresolved_order else
                     f"Failing dependencies form a cycle around {svc} without a clear onset order.")
                    if role == "INSUFFICIENT_EVIDENCE"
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
                alt_sup = tuple(dict.fromkeys(sig["fault_support"][alt_fault]))
                alt_ctr = tuple(dict.fromkeys(sig["fault_counter"][alt_fault]))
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
            }
            for h in root_hyps
        )
        recs = []
        for h in root_hyps:
            tmpl = RECOVERY_TEMPLATES.get(h.fault_class)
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
        recommendations = tuple(recs)
    elif not any_degraded and any(sig["healthy_ids"] for sig in signals.values()) and not unavailable_records:
        if missing_primary:
            decision = "ABSTAIN"
            abstention_reasons.append("MISSING_PRIMARY_TELEMETRY")
        elif any(sig["ambiguous_health_ids"] for sig in signals.values()):
            decision = "ABSTAIN"
            abstention_reasons.append("AMBIGUOUS_PRIMARY_HEALTH")
        else:
            decision = "NO_FAULT_CONFIRMED"
        root_out = ()
        recommendations = ()
    else:
        decision = "ABSTAIN"
        abstention_reasons.append("INSUFFICIENT_OBSERVATION_COVERAGE")
        root_out = ()
        recommendations = ()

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
            "total_records": len(records),
            "fresh_valid": len(valid_records),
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
               if require_measured_dependency_order else {}),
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
        if str(body.get("dependency", "")).lower() in {"unavailable", "down", "error"}:
            wanted.add("service_dependencies")
        if str(body.get("database", "")).lower() in {"unhealthy", "contended", "timeout", "migration_required"}:
            wanted.add("postgresql_observation")
        error = str(body.get("error", "")).lower()
        if "config" in error or "mismatch" in error:
            wanted.add("deployment_config_change")
        if any(token in error for token in ("queue", "pool", "overload")):
            wanted.add("resource_queue_metrics")
    return wanted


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

            # General fallback priority order: cheap structural clues -> logs/resources -> DB -> traces/metrics.
            for fallback in (
                "service_dependencies",
                "deployment_config_change",
                "postgresql_observation",
                "resource_queue_metrics",
                "application_logs",
                "timeseries_metrics",
                "distributed_traces",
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
                # Early stop ONLY when we have a corroborated non-ambiguous root cause AND we have checked
                # dependencies (when available) so we don't misattribute a propagated symptom as root cause,
                # OR when stale/corrupted evidence forces immediate safe abstention!
                if "ALL_EVIDENCE_STALE" in interim.abstention_reasons or "CORRUPTED_EVIDENCE_DIGEST" in interim.abstention_reasons:
                    break
                deps_checked_or_absent = (
                    "service_dependencies" in probed_kinds
                    or "service_dependencies" not in available_probes
                )
                if (
                    interim.decision == "RECOMMEND_RECOVERY"
                    and deps_checked_or_absent
                    and all(rc["ordinal_score"] >= 4.5 for rc in interim.root_causes)
                    and probes_used >= 2
                    and witnesses.issubset(probed_kinds)
                ):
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
