"""Governed runtime bridge connecting Temporal investigation to the causal intelligence engine.

Design guarantees:
- Every observation goes through `invoke_operational_probe` (allowlisted, budgeted, capability-gated,
  concurrency-bounded, redacted, SHA-256 hashed with metadata binding, persisted to PostgreSQL
  `Evidence` + `ProbeCall`, and replay-safe).
- Abandoned RESERVED probe leases are deterministically terminalized before continuing (R07).
- Validated experience memory is retrieved solely through `backend.memory.lessons.retrieve_active_lessons`
  and re-checked against consent before publication.
- Every persisted `Evidence` row is integrity- and metadata-verified from PostgreSQL before entering
  `analyze_operational_evidence`, preserving measured values and explicit UNKNOWN/None (R03, R10).
- Authority (incident state, target registration/revision) is revalidated before publication (R06).
- All 5 causal hypothesis roles survive persistence without collapsing INSUFFICIENT_EVIDENCE to REFUTED (R08).
- Recommendations are published only on consistent, valid, non-abstained assessments (R09).
- Never creates an `IncidentPlan` for external execution or calls any effect adapter; always returns
  `"ABSTAINED"` so `IncidentWorkflow` projects `NEEDS_REVIEW` for human operator inspection.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.adapters.simulator import utc
from backend.investigator.baseline import _write_step_tx
from backend.investigator.causal_engine import (
    InvestigationReport,
    _is_injection_text,
    analyze_operational_evidence,
    health_witnesses,
)
from backend.investigator.diagnosis_scope import (
    incomplete_scope_reasons,
    root_claim_is_scoped,
)
from backend.investigator.direct_fault_evidence import (
    _SQLITE_CAPACITY_CODES,
    _SQLITE_CONCURRENCY_CODES,
)
from backend.investigator.evidence_model import (
    OperationalEvidenceRecord,
    build_evidence_record,
    named_dependency_edges,
)
from backend.investigator.historical_admission import build_historical_admission_receipt
from backend.models import (
    DecisionAssessment,
    Evidence,
    HypothesisStep,
    Incident,
    ProbeCall,
)
from backend.native_database_terminal import postgres_terminal_mechanism
from backend.probes.gateway import ProbeDenied, ProbeResult
from backend.probes.operational_gateway import (
    BLOCKED_INCIDENT_STATES,
    OPS_KIND,
    OPS_SOURCE_VERSION,
    _target_hash,
    invoke_operational_probe,
    recover_abandoned_reservations,
)
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    bounded_queue_measurement,
    get_operational_target,
    parse_compact_postgres_terminal,
    parse_compact_runtime_trial,
    parse_compact_sqlite_terminal,
    parse_loaded_revision,
    runtime_diagnostic_fields_valid,
)
from backend.settings import get_settings

CAUSAL_MODEL_ID = "causal-engine-v1"
CAUSAL_FEATURE_VERSION = "operational-causal-v1"
CAUSAL_THRESHOLD_VERSION = "UNCALIBRATED-causal-gates-v1"

FIXED_OPS_PROBE_ORDER: tuple[str, ...] = (
    "ops.health",
    "ops.logs",
    "ops.resources",
    "ops.config",
    "ops.dependencies",
    "ops.postgres",
)

# Memory hints only guide probe ordering; fresh evidence always decides outcomes.
_LESSON_PROBE_HINTS: dict[str, tuple[str, ...]] = {
    "CHECK_VERSION": ("ops.config", "ops.dependencies"),
    "PROBE_HEALTH_FIRST": ("ops.dependencies", "ops.postgres"),
    "ESCALATE_UNCERTAIN": ("ops.dependencies",),
}

_ROLE_TO_STATUS: dict[str, str] = {
    "ROOT_CAUSE": "SUPPORTED",
    "CONTRIBUTING_FACTOR": "SUPPORTED",
    "SYMPTOM": "CANDIDATE",
    "REFUTED": "REFUTED",
    "INSUFFICIENT_EVIDENCE": "INSUFFICIENT_EVIDENCE",
}

_HEALTH_STATE_FROM_CODE = {
    "H": "HEALTHY",
    "D": "DEGRADED",
    "X": "UNREACHABLE",
}


def _from_ms(ms: object) -> datetime | None:
    if type(ms) is not int or ms < 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _receipt_json(raw: str) -> object:
    """A digest binds the bytes, not an ambiguous or non-finite JSON interpretation."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate receipt field")
            result[key] = value
        return result

    def reject_constant(token):
        raise ValueError(f"invalid receipt number: {token}")

    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non-finite receipt number")
        return value

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant,
                      parse_float=finite_float)


def _current_health_service_clocks(
    services: object, observed: datetime, collected: datetime,
) -> dict[str, datetime] | None:
    """Validate current compact health timestamps before admitting any service.

    Gateway v2 stores the oldest reported observation in the row. It emits an
    individual timestamp only for a service not observed at collection time.
    Preserve the conservative row clock for historical compact receipts lacking
    all individual timestamps rather than guessing they were newly observed.
    """
    if not isinstance(services, dict) or observed > collected:
        return None
    explicit: dict[str, datetime] = {}
    for service, info in services.items():
        if (not isinstance(service, str) or not 1 <= len(service) <= 128
                or not isinstance(info, dict)
                or ("s" in info and not isinstance(info["s"], str))
                or ("ok" in info and type(info["ok"]) is not bool)):
            return None
        latency = info.get("l")
        status = info.get("c")
        legacy_status = info.get("code")
        state = info.get("s")
        if (latency is not None and not _measured_number(latency)
                or any(code is not None and (
                    not _measured_number(code, integral=True, upper=599) or code < 100)
                    for code in (status, legacy_status))
                or (state is not None and state not in (*_HEALTH_STATE_FROM_CODE, "U"))
                or (state == "H" and any(code is not None and code != 200 for code in (status, legacy_status)))
                or (state == "X" and any(code is not None for code in (status, legacy_status)))
                or (state is not None and "ok" in info
                    and (state == "U" or info["ok"] is not (state == "H")))
                or ("code" in info and "c" in info and legacy_status != status)
                or (state is None and info.get("ok") is True
                    and legacy_status is not None and legacy_status != 200)
                or any(info.get(key) is not None and not isinstance(info[key], str)
                       for key in ("db", "dep", "e", "x", "r", "err"))):
            return None
        if "o" in info:
            timestamp = _from_ms(info["o"])
            # Source timestamps are clamped at collection by the collector;
            # the bound row is the oldest service observation, not its latest.
            if timestamp is None or not observed <= timestamp <= collected:
                return None
            explicit[service] = timestamp
    if explicit and min(explicit.values()) != observed:
        return None
    omitted_time = collected if explicit or observed == collected else observed
    return {service: explicit.get(service, omitted_time) for service in services}


def _measured_number(value: object, *, integral: bool = False, upper: float | None = None) -> bool:
    """Numbers are observations, not coercible booleans or text."""
    if type(value) not in ((int,) if integral else (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0 and (upper is None or value <= upper)
    except OverflowError:
        return False


def _numeric_alias_conflict(
    body: dict[str, Any], primary: str, alternate: str, *,
    integral: bool = False, upper: float | None = None,
) -> bool:
    """Both named coordinates, when supplied, must describe one valid observation.

    Do not coerce a bool, a count-like float or a string into equivalence.
    Explicit null is not permission to select the other, conflicting value.
    A single historical alias remains supported by the measurement reader.
    """
    if primary not in body or alternate not in body:
        return False
    first, second = body[primary], body[alternate]
    if first is None or second is None:
        return first is not second
    return (
        not _measured_number(first, integral=integral, upper=upper)
        or not _measured_number(second, integral=integral, upper=upper)
        or first != second
    )


def _current_measurement_state(
    kind: str, body: dict[str, Any], *, registered_trial: bool = False, registered_queue: bool = False,
) -> str:
    """Check compact measurement semantics before normalization.

    Missing observations remain unavailable, including earlier sparse receipts.
    Contradictory or malformed supplied values are corrupt, not measurements.
    """
    if kind == "application_logs":
        total, errors, ratio = (body.get(key) for key in ("total", "errors", "ratio"))
        if any(value is None for value in (total, errors, ratio)):
            return "UNAVAILABLE"
        categories = body.get("cats", {})
        if (not _measured_number(total, integral=True, upper=500)
                or not _measured_number(errors, integral=True, upper=total)
                or not _measured_number(ratio, upper=1.0)
                or abs(ratio - (errors / total if total else 0.0)) > 0.000050001
                or not isinstance(categories, dict)
                or any(not isinstance(key, str) or not _measured_number(value, integral=True, upper=errors)
                       or value == 0 for key, value in categories.items())
                or sum(categories.values()) > errors):
            return "CORRUPTED"
    elif kind == "resource_queue_metrics":
        if (_numeric_alias_conflict(body, "qd", "qdepth", integral=True, upper=2**53 - 1)
                or _numeric_alias_conflict(body, "qw", "qwait_ms")):
            return "CORRUPTED"
        values = (
            (body.get("cpu"), False, 1.0), (body.get("mem"), False, 1.0),
            (body.get("pool"), False, 1.0),
            (body.get("qd", body.get("qdepth")), True, 2**53 - 1),
            (body.get("qw", body.get("qwait_ms")), False, None),
        )
        if any(value is not None and not _measured_number(value, integral=integral, upper=upper)
               for value, integral, upper in values):
            return "CORRUPTED"
        if all(value is None for value, _, _ in values):
            return "UNAVAILABLE"
        saturated = body.get("sat")
        if type(saturated) is not bool:
            return "CORRUPTED"
        # The gateway computes saturation before rounding continuous values
        # to four decimals. Equality at the rounded boundary cannot attest
        # either outcome. The latest producer supplies a bounded integral
        # queue count; the 50-item threshold is exact in that representation.
        limits = (0.85, 0.85, 0.85, 50, 2000.0)
        definitely_saturated = any(
            value is not None and (value >= limit if integral else value > limit)
            for (value, integral, _), limit in zip(values, limits, strict=True)
        )
        possibly_saturated = any(
            value is not None and value >= limit
            for (value, _, _), limit in zip(values, limits, strict=True)
        )
        if registered_queue and (
            body.get("qd") == body.get("qc") or body["qw"] >= 2000.0
        ):
            definitely_saturated = possibly_saturated = True
        if (saturated and not possibly_saturated) or (not saturated and definitely_saturated):
            return "CORRUPTED"
    elif kind == "runtime_diagnostics":
        running, schema, engine = (body.get(key) for key in (
            "process_running", "schema_present", "database_engine",
        ))
        if not runtime_diagnostic_fields_valid(running, schema, engine):
            return "CORRUPTED"
        if running is None and schema is None and not registered_trial:
            return "UNAVAILABLE"
    elif kind == "service_dependencies":
        edges = body.get("edges")
        if not isinstance(edges, list) or len(named_dependency_edges(edges)) != len(edges):
            return "CORRUPTED"
    elif kind == "postgresql_observation":
        if any(_numeric_alias_conflict(body, primary, alternate, integral=integral)
               for primary, alternate, integral in (
                   ("lw", "lock_wait", True), ("ug", "ungranted", True),
                   ("mw", "max_wait_s", False), ("cu", "util", False),
               )):
            return "CORRUPTED"
        values = (
            (body.get("lw", body.get("lock_wait")), True),
            (body.get("ug", body.get("ungranted")), True),
            (body.get("mw", body.get("max_wait_s")), False),
            (body.get("cu", body.get("util")), False),
        )
        if any(value is not None and not _measured_number(value, integral=integral)
               for value, integral in values):
            return "CORRUPTED"
        if any(value is None for value, _ in values):
            return "UNAVAILABLE"
        ok = body.get("ok")
        if type(ok) is not bool:
            return "CORRUPTED"
        # Positive local lock counts imply contention for the actual collector.
        # No local locks does NOT establish health: cluster capacity may cause
        # contention even with a low database-specific utilization ratio.
        if ok and (values[0][0] > 0 or values[1][0] > 0):
            return "CORRUPTED"
    return "OBSERVED"


def _matches_registered_producer_scope(
    source: str, body: dict[str, Any], config: OperationalTargetConfig,
) -> bool:
    """Collector-specific subject and topology authority from the exact registry."""
    if source == "ops.health":
        services = body.get("services")
        # The gateway emits one record for every configured endpoint, including
        # explicit unavailable records. A partial roster cannot confirm all clear.
        return isinstance(services, dict) and set(services) == set(config.health_endpoints)
    if source == "ops.dependencies":
        edges = body.get("edges")
        return (isinstance(edges, list) and len(edges) == len(config.dependencies)
                and named_dependency_edges(edges) == set(config.dependencies))
    service = body.get("service")
    if not isinstance(service, str):
        return False
    if source == "ops.postgres":
        return config.postgres_service is not None and service == config.postgres_service
    if source == "ops.runtime":
        registered = config.runtime_diagnostics
        return (registered is not None and service == registered.service
                and body.get("database_engine") == registered.database_engine)
    if source == "ops.config" and config.config_measurement_profile is not None:
        return service == config.config_measurement_profile.service
    if source == "ops.resources" and config.resource_measurement_profile is not None:
        return service == config.resource_measurement_profile.service
    endpoint = {
        "ops.config": config.config_endpoint, "ops.resources": config.resources_endpoint,
        "ops.logs": config.logs_endpoint,
    }.get(source)
    return endpoint is not None and service in config.services


def _runtime_functional_payload(
    body: dict[str, Any], config: OperationalTargetConfig | None,
) -> dict[str, Any]:
    source = config.runtime_diagnostics if config is not None else None
    contract = source.functional_contract if source is not None else None
    if contract is None:
        return {}
    trial = parse_compact_runtime_trial(body.get("trial"))
    payload: dict[str, Any] = {"functional_observation_available": False}
    if trial is not None:
        payload = {
            "functional_observation_available": True,
            "attempted_sample_count": 1,
            "completed_sample_count": 1,
            "contract_failures": int(contract.expected != trial.actual),
            "functional_observations": [{
                "trial_id": trial.trial_id, "operation": contract.operation,
                "expected": contract.expected, "actual": trial.actual,
                "equality_contract": {"operator": contract.operator, "operands": list(contract.operands)},
            }],
            "execution_observations": [{
                "trial_id": trial.trial_id, "operation": contract.operation, "outcome": "RETURNED",
                "dependency_attempts": [],
            }],
        }
    return payload


def _runtime_sqlite_payload(
    body: dict[str, Any], config: OperationalTargetConfig | None,
) -> dict[str, Any]:
    source = config.runtime_diagnostics if config is not None else None
    profile = source.sqlite_operation_profile if source is not None else None
    if profile is None:
        return {}
    terminal = parse_compact_sqlite_terminal(body.get("sqlite_terminal"))
    if terminal is None:
        return {"sqlite_terminal_observation_available": False}
    payload: dict[str, Any] = {
        "sqlite_terminal_observation_available": True,
        "sqlite_terminal_outcome": terminal.outcome,
        "sqlite_terminal_operation": profile.operation,
        "sqlite_terminal_trial_id": terminal.trial_id,
        "sqlite_terminal_code": terminal.code,
        "sqlite_terminal_exception_type": terminal.exception_type,
    }
    if (terminal.outcome == "EXCEPTION" and terminal.exception_type == "OperationalError"
            and terminal.code in _SQLITE_CONCURRENCY_CODES | _SQLITE_CAPACITY_CODES):
        # Only a recognized measured local failure is fed to the direct detector.
        # Other native codes remain observed terminal events, unclassified.
        # A returned event carries neither fabricated arithmetic data nor a
        # statement about the correctness of its returned value.
        payload.update({
            "attempted_sample_count": 1, "completed_sample_count": 0,
            "contract_failures": 0, "functional_observations": [],
            "execution_observations": [{
                "trial_id": terminal.trial_id, "operation": profile.operation,
                "outcome": "EXCEPTION", "exception_type": terminal.exception_type,
                "dependency_attempts": [], "database_engine": "sqlite",
                "sqlite_errorcode": terminal.code,
            }],
        })
    return payload


def _runtime_postgres_payload(
    body: dict[str, Any], config: OperationalTargetConfig | None,
) -> dict[str, Any]:
    source = config.runtime_diagnostics if config is not None else None
    profile = source.postgres_operation_profile if source is not None else None
    if profile is None:
        return {}
    terminal = parse_compact_postgres_terminal(body.get("postgres_terminal"))
    if terminal is None:
        return {"postgres_terminal_observation_available": False}
    payload: dict[str, Any] = {
        "postgres_terminal_observation_available": True,
        "postgres_terminal_outcome": terminal.outcome,
        "postgres_terminal_operation": profile.operation,
        "postgres_terminal_trial_id": terminal.trial_id,
        "postgres_terminal_sqlstate": terminal.sqlstate,
        "postgres_terminal_exception_type": terminal.exception_type,
    }
    if (terminal.outcome == "EXCEPTION"
            and postgres_terminal_mechanism(terminal.sqlstate, terminal.exception_type) is not None):
        payload.update({
            "attempted_sample_count": 1, "completed_sample_count": 0,
            "contract_failures": 0, "functional_observations": [],
            "execution_observations": [{
                "trial_id": terminal.trial_id, "operation": profile.operation,
                "outcome": "EXCEPTION", "exception_type": terminal.exception_type,
                "dependency_attempts": [], "database_engine": "postgres",
                "sqlstate": terminal.sqlstate,
            }],
        })
    return payload


def _registered_config_payload(body: dict[str, Any], config: OperationalTargetConfig | None) -> dict[str, Any] | None:
    """Replay loaded-revision equality from the exact registry-bound receipt."""
    profile = config.config_measurement_profile if config is not None else None
    typed = any(k in body for k in ("cp", "pr", "lr"))
    if profile is None:
        return None if typed else {}
    if not typed:
        return {"config_measurement_available": False}
    observed = parse_loaded_revision(body.get("lr"))
    if (body.get("cp") != profile.profile or body.get("pr") != profile.expected_revision
            or observed is None or type(body.get("mismatch")) is not bool
            or body["mismatch"] != (profile.expected_revision != observed)
            or body.get("changed") is not None or body.get("ca") is not None):
        return None
    return {
        "config_measurement_available": True,
        "configuration_measurement_scope": "registered_loaded_revision",
        "expected_loaded_revision": profile.expected_revision,
        "observed_loaded_revision": observed,
        "config_mismatch": body["mismatch"],
    }


def _registered_missing_cell(
    row: Evidence, config: OperationalTargetConfig | None,
) -> tuple[str, str | None]:
    if config is not None:
        if row.source == "ops.config" and config.config_measurement_profile is not None:
            return config.config_measurement_profile.service, config.revision
        if (row.source == "ops.runtime" and config.runtime_diagnostics is not None
                and (config.runtime_diagnostics.functional_contract is not None
                     or config.runtime_diagnostics.sqlite_operation_profile is not None
                     or config.runtime_diagnostics.postgres_operation_profile is not None)):
            return config.runtime_diagnostics.service, config.revision
        if row.source == "ops.resources" and config.resource_measurement_profile is not None:
            return config.resource_measurement_profile.service, config.revision
    return row.target_id, None


def _evidence_rows_to_records(
    rows: list[Evidence],
    *,
    expected_revision: str | None = None,
    expected_target_id: str | None = None,
    expected_target_config: OperationalTargetConfig | None = None,
) -> tuple[list[OperationalEvidenceRecord], list[str]]:
    """Convert persisted PostgreSQL Evidence rows into verified OperationalEvidenceRecords.

    Verifies SHA-256 digest and embedded `_m` provenance metadata (target hash, timestamps,
    target configuration revision) without fabricating unmeasured fields.
    """
    records: list[OperationalEvidenceRecord] = []
    corrupted_ids: list[str] = []

    for row in rows:
        # Historical formats stay readable by unscoped consumers, but cannot
        # establish a diagnosis for the currently registered configuration.
        if expected_revision is not None and row.source_version != OPS_SOURCE_VERSION:
            continue
        ev_id = str(row.id)
        if expected_target_id is not None and row.target_id != expected_target_id:
            corrupted_ids.append(ev_id)
            continue
        if hashlib.sha256(row.redacted_excerpt.encode("utf-8")).hexdigest() != row.sha256:
            corrupted_ids.append(ev_id)
            continue
        try:
            body = _receipt_json(row.redacted_excerpt)
        except (ValueError, RecursionError):
            corrupted_ids.append(ev_id)
            continue
        if not isinstance(body, dict):
            corrupted_ids.append(ev_id)
            continue

        obs_at = utc(row.observed_at)
        col_at = utc(row.captured_at) if row.captured_at is not None else obs_at

        meta = body.get("_m")
        if row.source_version == OPS_SOURCE_VERSION:
            # Content integrity alone does not prove the probe could observe this modality.
            source_kind = OPS_KIND.get(row.source)
            if source_kind is None or body.get("kind") != source_kind:
                corrupted_ids.append(ev_id)
                continue
            if not isinstance(meta, dict):
                corrupted_ids.append(ev_id)
                continue
            if meta.get("t") != _target_hash(row.target_id):
                corrupted_ids.append(ev_id)
                continue
            meta_obs = _from_ms(meta.get("o"))
            meta_col = _from_ms(meta.get("c"))
            if (meta_obs is None or meta_col is None or meta_obs > meta_col
                    or (row.captured_at is not None and meta_col > col_at + timedelta(seconds=2))):
                corrupted_ids.append(ev_id)
                continue
            if abs((obs_at - meta_obs).total_seconds()) > 2.0:
                corrupted_ids.append(ev_id)
                continue
            obs_at, col_at = meta_obs, meta_col
            rev = meta.get("r")
            if rev == "abandoned":
                # The gateway uses this marker only for an unavailable receipt.
                if row.validity == "VALID":
                    corrupted_ids.append(ev_id)
                    continue
            elif (not isinstance(rev, str) or not rev
                    or (expected_revision is not None and rev != expected_revision)):
                corrupted_ids.append(ev_id)
                continue

        if row.validity != "VALID":
            sk = OPS_KIND.get(row.source)
            if sk is not None:
                missing_service, missing_version = _registered_missing_cell(row, expected_target_config)
                records.append(build_evidence_record(
                    evidence_id=ev_id,
                    source_kind=sk,  # type: ignore[arg-type]
                    target_service=missing_service,
                    source_id=row.source,
                    source_version=row.source_version,
                    observed_at=obs_at,
                    ingested_at=col_at,
                    target_version=missing_version,
                    availability="UNAVAILABLE",
                    payload={"status": "UNAVAILABLE", "why": str(body.get("why", "UNAVAILABLE"))[:32]},
                ))
            continue

        kind = body.get("kind")
        functional_payload: dict[str, Any] = {}
        queue_payload: dict[str, Any] = {}
        config_payload: dict[str, Any] = {}
        if row.source_version == OPS_SOURCE_VERSION:
            if expected_target_config is not None and not _matches_registered_producer_scope(
                row.source, body, expected_target_config,
            ):
                corrupted_ids.append(ev_id)
                continue
            if kind == "runtime_diagnostics":
                functional_payload = {
                    **_runtime_functional_payload(body, expected_target_config),
                    **_runtime_sqlite_payload(body, expected_target_config),
                    **_runtime_postgres_payload(body, expected_target_config),
                }
                if ((body.get("trial") is not None and not functional_payload.get("functional_observation_available"))
                    or (body.get("sqlite_terminal") is not None
                        and not functional_payload.get("sqlite_terminal_observation_available"))
                    or (body.get("postgres_terminal") is not None
                        and not functional_payload.get("postgres_terminal_observation_available"))):
                    corrupted_ids.append(ev_id)
                    continue
            if kind == "deployment_config_change":
                typed_config = _registered_config_payload(body, expected_target_config)
                if typed_config is None:
                    corrupted_ids.append(ev_id)
                    continue
                config_payload = typed_config
            if kind == "resource_queue_metrics":
                profile = expected_target_config.resource_measurement_profile if expected_target_config else None
                typed = any(k in body for k in ("qc", "qa", "qb", "qf"))
                if typed:
                    queue_measurement = bounded_queue_measurement(body, compact=True)
                    if profile is None or queue_measurement is None:
                        corrupted_ids.append(ev_id)
                        continue
                    queue_payload = {"queue_measurement_available": True, **queue_measurement}
                elif profile is not None:
                    queue_payload = {"queue_measurement_available": False}
            measurement_state = _current_measurement_state(
                kind, body, registered_trial=(
                    functional_payload.get("functional_observation_available") is True
                    or functional_payload.get("sqlite_terminal_observation_available") is True
                    or functional_payload.get("postgres_terminal_observation_available") is True
                ),
                registered_queue=queue_payload.get("queue_measurement_available") is True,
            )
            if (queue_payload.get("queue_measurement_available") is False
                    or config_payload.get("config_measurement_available") is False) and measurement_state == "OBSERVED":
                measurement_state = "UNAVAILABLE"
            if measurement_state == "CORRUPTED":
                corrupted_ids.append(ev_id)
                continue
            if measurement_state == "UNAVAILABLE":
                records.append(build_evidence_record(
                    evidence_id=ev_id, source_kind=kind,
                    # The sparse measurement still belongs to the same
                    # registered source cell; it must block older evidence.
                    target_service=(body["service"] if expected_target_config is not None
                        and isinstance(body.get("service"), str) else row.target_id),
                    source_id=row.source,
                    source_version=row.source_version, observed_at=obs_at,
                    ingested_at=col_at, availability="UNAVAILABLE",
                    target_version=expected_target_config.revision if (functional_payload or queue_payload or config_payload) and expected_target_config else None,
                    payload={"status": "UNAVAILABLE", "why": "MISSING_MEASUREMENTS"},
                ))
                continue
        health_clocks: dict[str, datetime] | None = None
        if kind == "service_health" and row.source_version == OPS_SOURCE_VERSION:
            health_clocks = _current_health_service_clocks(body.get("services"), obs_at, col_at)
            if health_clocks is None:
                corrupted_ids.append(ev_id)
                continue
        if kind == "service_health" and isinstance(body.get("services"), dict):
            for svc, info in sorted(body["services"].items()):
                if not isinstance(info, dict):
                    continue
                svc_obs = health_clocks[svc] if health_clocks is not None else (_from_ms(info.get("o")) or obs_at)
                code_s = info.get("s")
                if code_s == "U":
                    records.append(build_evidence_record(
                        evidence_id=ev_id,
                        source_kind="service_health",
                        target_service=str(svc),
                        source_id=row.source,
                        source_version=row.source_version,
                        observed_at=svc_obs,
                        ingested_at=col_at,
                        availability="UNAVAILABLE",
                        payload={"reason": str(info.get("r", "UNKNOWN")), "status_code": info.get("c")},
                    ))
                    continue
                if isinstance(code_s, str) and code_s in _HEALTH_STATE_FROM_CODE:
                    health_state = _HEALTH_STATE_FROM_CODE[code_s]
                    healthy_flag = health_state == "HEALTHY"
                    status_code = info.get("c")
                    latency = info.get("l")
                    transport_err = info.get("x")
                else:
                    # Backward compatibility with legacy v1 rows without fabricating UNKNOWN as healthy.
                    if "ok" not in info:
                        records.append(build_evidence_record(
                            evidence_id=ev_id, source_kind="service_health", target_service=str(svc),
                            source_id=row.source, source_version=row.source_version,
                            observed_at=svc_obs, ingested_at=col_at, availability="UNAVAILABLE",
                            payload={"reason": "MISSING_HEALTH_STATE"},
                        ))
                        continue
                    healthy_flag = bool(info["ok"])
                    health_state = "HEALTHY" if healthy_flag else "DEGRADED"
                    status_code = info.get("code")
                    latency = None
                    transport_err = info.get("err")
                body_fields: dict[str, Any] = {}
                if info.get("db"):
                    body_fields["database"] = info["db"]
                if info.get("dep"):
                    body_fields["dependency"] = info["dep"]
                if info.get("e"):
                    body_fields["error"] = info["e"]
                records.append(build_evidence_record(
                    evidence_id=ev_id,
                    source_kind="service_health",
                    target_service=str(svc),
                    source_id=row.source,
                    source_version=row.source_version,
                    observed_at=svc_obs,
                    ingested_at=col_at,
                    payload={
                        "status_code": status_code,
                        "healthy": healthy_flag,
                        "health_state": health_state,
                        "latency_ms": float(latency) if isinstance(latency, (int, float)) else None,
                        "transport_error": transport_err,
                        "body_fields": body_fields,
                    },
                ))
        elif kind == "runtime_diagnostics" and row.source == "ops.runtime" and row.source_version == OPS_SOURCE_VERSION:
            service = body.get("service")
            if not isinstance(service, str) or not 1 <= len(service) <= 64:
                corrupted_ids.append(ev_id)
                continue
            records.append(build_evidence_record(
                evidence_id=ev_id, source_kind="runtime_diagnostics", target_service=service,
                source_id=row.source, source_version=row.source_version, observed_at=obs_at, ingested_at=col_at,
                target_version=expected_target_config.revision if functional_payload and expected_target_config else None,
                payload={**{key: body.get(key) for key in ("process_running", "schema_present", "database_engine")},
                         **functional_payload},
            ))
        elif kind == "service_dependencies" and isinstance(body.get("edges"), list):
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="service_dependencies",
                target_service=row.target_id,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                ingested_at=col_at,
                payload={"edges": body["edges"], "provenance": body.get("prov", "registry")},
            ))
        elif kind == "postgresql_observation":
            svc = str(body.get("service") or "postgres")
            ok_flag = body.get("ok")
            if not isinstance(ok_flag, bool):
                corrupted_ids.append(ev_id)
                continue
            lw = body.get("lw") if "lw" in body else body.get("lock_wait")
            ug = body.get("ug") if "ug" in body else body.get("ungranted")
            mw = body.get("mw") if "mw" in body else body.get("max_wait_s")
            cu = body.get("cu") if "cu" in body else body.get("util")
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="postgresql_observation",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                ingested_at=col_at,
                payload={
                    "reachable": True,
                    "contended": not ok_flag,
                    "lock_waiting_queries": int(lw) if isinstance(lw, int) else 0,
                    "ungranted_locks": int(ug) if isinstance(ug, int) else 0,
                    "max_lock_wait_seconds": float(mw) if isinstance(mw, (int, float)) else 0.0,
                    "connection_utilization": float(cu) if isinstance(cu, (int, float)) else None,
                    "stats_scope": body.get("sc"),
                },
            ))
        elif kind == "deployment_config_change":
            svc = str(body.get("service") or row.target_id)
            if config_payload:
                records.append(build_evidence_record(
                    evidence_id=ev_id, source_kind="deployment_config_change", target_service=svc,
                    source_id=row.source, source_version=row.source_version,
                    observed_at=obs_at, ingested_at=col_at, target_version=expected_target_config.revision,
                    payload=config_payload,
                ))
                continue
            changed = body.get("changed")
            mismatch = body.get("mismatch")
            if not isinstance(changed, bool) or not isinstance(mismatch, bool):
                corrupted_ids.append(ev_id)
                continue
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="deployment_config_change",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                ingested_at=col_at,
                payload={
                    "change_detected": changed,
                    "change_type": body.get("ct"),
                    "from_version": body.get("from"),
                    "to_version": body.get("to"),
                    "config_mismatch": mismatch,
                    "changed_at": body.get("ca"),
                },
            ))
        elif kind == "resource_queue_metrics":
            svc = str(body.get("service") or row.target_id)
            sat = body.get("sat")
            if not isinstance(sat, bool):
                corrupted_ids.append(ev_id)
                continue
            qd = body.get("qd") if "qd" in body else body.get("qdepth")
            qw = body.get("qw") if "qw" in body else body.get("qwait_ms")
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="resource_queue_metrics",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                ingested_at=col_at,
                target_version=expected_target_config.revision if queue_payload and expected_target_config else None,
                payload={
                    "cpu_utilization": float(body["cpu"]) if isinstance(body.get("cpu"), (int, float)) else None,
                    "memory_utilization": float(body["mem"]) if isinstance(body.get("mem"), (int, float)) else None,
                    "pool_utilization": float(body["pool"]) if isinstance(body.get("pool"), (int, float)) else None,
                    "queue_depth": int(qd) if isinstance(qd, int) else None,
                    "queue_wait_ms": float(qw) if isinstance(qw, (int, float)) else None,
                    "saturated": sat,
                    **queue_payload,
                },
            ))
        elif kind == "application_logs":
            svc = str(body.get("service") or row.target_id)
            records.append(build_evidence_record(
                evidence_id=ev_id,
                source_kind="application_logs",
                target_service=svc,
                source_id=row.source,
                source_version=row.source_version,
                observed_at=obs_at,
                ingested_at=col_at,
                payload={
                    "total_lines": int(body.get("total", 0)),
                    "error_count": int(body.get("errors", 0)),
                    "error_ratio": float(body.get("ratio", 0.0)),
                    "error_categories": dict(body.get("cats") or {}),
                    "first_error_timestamp": body.get("ft"),
                },
            ))
    return records, corrupted_ids


def project_operational_dependency_impact(
    rows: list[Evidence], target: OperationalTargetConfig, targets: set[str], *, now: datetime,
) -> list[dict[str, Any]]:
    """Read-only dependent topology with separately observed health, not a causal claim."""
    if not target.dependencies or not targets:
        return []
    current = [
        row for row in rows
        if row.source in {"ops.dependencies", "ops.health"}
        and row.target_id == target.target_id and row.tenant_id == target.tenant_id
    ]
    records, corrupted = _evidence_rows_to_records(current, expected_revision=target.revision)
    if corrupted:
        return []

    topologies = [
        record for record in records
        if record.source_id == "ops.dependencies" and record.source_kind == "service_dependencies"
    ]
    if not topologies:
        return []
    topology = max(topologies, key=lambda rec: (rec.observed_at, rec.ingested_at, rec.evidence_id))
    edges = named_dependency_edges(topology.payload.get("edges"))
    if topology.freshness(now) != "FRESH" or edges != set(target.dependencies):
        return []

    callers: dict[str, set[str]] = {}
    for caller, dependency in edges:
        callers.setdefault(dependency, set()).add(caller)

    health: dict[str, list[OperationalEvidenceRecord]] = {}
    for record in records:
        if record.source_id == "ops.health" and record.source_kind == "service_health":
            health.setdefault(record.target_service, []).append(record)

    def dependent(service: str) -> dict[str, Any]:
        observations = health.get(service, [])
        result = {"service": service, "health": "UNVERIFIED", "health_evidence_id": None}
        if not observations:
            return result
        timestamp = max(rec.observed_at for rec in observations)
        latest = [rec for rec in observations if rec.observed_at == timestamp]
        states = {
            rec.payload.get("health_state") if rec.freshness(now) == "FRESH" else None
            for rec in latest
        }
        if len(states) == 1 and next(iter(states)) in {"HEALTHY", "DEGRADED", "UNREACHABLE"}:
            result["health"] = next(iter(states))
            result["health_evidence_id"] = min(rec.evidence_id for rec in latest)
        return result

    out = []
    for service in sorted(targets):
        reachable = {service}
        todo = [service]
        while todo:
            for caller in callers.get(todo.pop(), set()):
                if caller not in reachable:
                    reachable.add(caller)
                    todo.append(caller)
        reachable.remove(service)
        if reachable:
            out.append({
                "target_service": service,
                "dependency_evidence_id": topology.evidence_id,
                "dependents": [dependent(caller) for caller in sorted(reachable)],
            })
    return out


def _incident_scope_incomplete(report: InvestigationReport) -> bool:
    """Explicit incomplete/scoped observations do not grant recovery authority."""
    return bool(incomplete_scope_reasons(report.evidence_summary))


def _actionable_report_roots(report: InvestigationReport) -> tuple[dict[str, Any], ...]:
    if _incident_scope_incomplete(report):
        return ()
    return tuple(rc for rc in report.root_causes if not root_claim_is_scoped(rc))


def _report_to_workbench_hypotheses(
    report: InvestigationReport,
    *,
    target_id: str,
    allow_recommendations: bool,
    assessment_invalidated: bool = False,
) -> list[dict[str, Any]]:
    """Translate InvestigationReport into bounded HypothesisStep.competing_hypotheses JSON.

    Preserves all 5 roles faithfully (never maps INSUFFICIENT_EVIDENCE to REFUTED) and only
    attaches recommendations when `allow_recommendations` is True.
    """
    allow_recommendations = allow_recommendations and not _incident_scope_incomplete(report)
    scoped_root_keys = {
        (rc.get("service"), rc.get("fault_class")) for rc in report.root_causes
        if isinstance(rc, dict) and root_claim_is_scoped(rc)
        and isinstance(rc.get("service"), str) and isinstance(rc.get("fault_class"), str)
    }
    recs_by_key = (
        {
            (rec.target_service, rec.fault_class): {
                "target_service": rec.target_service,
                "fault_class": rec.fault_class,
                "action_objective": rec.action_objective,
                "supporting_evidence_ids": list(rec.supporting_evidence_ids),
                "required_authorization": rec.required_authorization,
                "rollback_plan": rec.rollback_plan,
                "postcondition_checks": list(rec.postcondition_checks),
                "auto_execute": False,
            }
            for rec in report.recommendations if (rec.target_service, rec.fault_class) not in scoped_root_keys
        }
        if allow_recommendations and not assessment_invalidated
        else {}
    )
    out: list[dict[str, Any]] = []
    seen_causes: set[tuple[str, str]] = set()
    for hyp in report.hypotheses:
        key = (hyp.service, hyp.fault_class)
        if key in seen_causes:
            continue
        seen_causes.add(key)
        role = hyp.role
        local_scope = {
            "verified_conditional_local_operation_failure": "observed_operation_given_realized_inputs",
            "verified_local_database_concurrency_failure": "observed_local_database_concurrency_failure",
            "verified_local_postgresql_concurrency_failure": "observed_local_postgresql_concurrency_failure",
            "verified_local_database_capacity_failure": "observed_local_database_capacity_failure",
            "verified_local_queue_admission_failure": "observed_local_queue_admission_failure",
            "verified_local_loaded_revision_mismatch": "observed_local_loaded_revision_mismatch",
        }.get(hyp.temporal_precedence)
        if (assessment_invalidated
                or (key in scoped_root_keys and local_scope is None)
                or (not allow_recommendations and report.decision == "ABSTAIN" and role == "ROOT_CAUSE")):
            role = "INSUFFICIENT_EVIDENCE"
        status = _ROLE_TO_STATUS.get(role, "INSUFFICIENT_EVIDENCE")
        if local_scope is not None and not assessment_invalidated:
            # Supported local operation, not an incident-cause certificate.
            role, status = "SYMPTOM", "SUPPORTED"
        entry: dict[str, Any] = {
            "cause": hyp.fault_class,
            "service": hyp.service,
            "role": role,
            "status": status,
            "supporting_evidence_ids": list(hyp.supporting_evidence_ids),
            "counter_evidence_ids": list(hyp.contradictory_evidence_ids),
            "score": 0 if assessment_invalidated else int(min(100, round(hyp.ordinal_score * 10))),
        }
        if local_scope is not None and not assessment_invalidated:
            entry.update({"scope": local_scope,
                          "incident_cause_certificate": False})
        if key in recs_by_key and role == "ROOT_CAUSE" and local_scope is None:
            entry["recommendation"] = recs_by_key[key]
        out.append(entry)

    if (assessment_invalidated or (not allow_recommendations and report.decision == "ABSTAIN")) and not any(
        h["role"] == "INSUFFICIENT_EVIDENCE" for h in out
    ):
        out.append({
            "cause": "unknown_degradation",
            "service": target_id,
            "role": "INSUFFICIENT_EVIDENCE",
            "status": "INSUFFICIENT_EVIDENCE",
            "supporting_evidence_ids": [],
            "counter_evidence_ids": [],
            "score": 0,
        })
    return out


def _health_collection_timed_out(result: ProbeResult | None) -> bool:
    """Recognize the gateway's explicit, non-authorizing timeout receipt."""
    if result is None or result.outcome != "UNAVAILABLE" or result.evidence_id is None:
        return False
    try:
        receipt = json.loads(result.excerpt)
    except ValueError:
        return False
    return (isinstance(receipt, dict) and receipt.get("kind") == OPS_KIND["ops.health"]
            and receipt.get("status") == "UNAVAILABLE" and receipt.get("why") == "COLLECTION_TIMEOUT")


def _select_adaptive_queue(
    health_excerpt: str,
    target_cfg: OperationalTargetConfig,
    lesson_rules: list[str],
) -> list[str]:
    """Choose highest-information read-only operational probes from health clues + validated memory."""
    queue: list[str] = []
    try:
        parsed = json.loads(health_excerpt)
    except ValueError:
        parsed = {}
    services = parsed.get("services") if isinstance(parsed, dict) else {}
    has_db_hint = False
    has_cfg_hint = False
    has_res_hint = False
    has_dep_hint = False
    has_log_hint = False
    if isinstance(services, dict):
        for info in services.values():
            if not isinstance(info, dict):
                continue
            raw_db = str(info.get("db", ""))
            if not _is_injection_text(raw_db) and raw_db.lower() in {"unhealthy", "contended", "timeout", "migration_required"}:
                has_db_hint = True
            raw_err = str(info.get("e", ""))
            err_s = "" if _is_injection_text(raw_err) else raw_err.lower()
            if "config" in err_s or ("mismatch" in err_s and "txn" not in err_s):
                has_cfg_hint = True
            if "queue" in err_s or "overload" in err_s or "pool" in err_s:
                has_res_hint = True
            if any(tok in err_s for tok in (
                "dns", "servfail", "bgp", "routing", "replication", "settlement", "txn mismatch", "2pc",
                "ledger", "reconcil", "duplicate txn", "auth decline", "payment auth", "fib mismatch",
            )):
                has_log_hint = True
            if info.get("x") or info.get("s") == "X" or str(info.get("dep", "")).lower() in {"unavailable", "down", "error"}:
                has_dep_hint = True

    if target_cfg.runtime_diagnostics is not None:
        queue.append("ops.runtime")
    if has_db_hint and target_cfg.postgres_service:
        queue.append("ops.postgres")
    if has_res_hint and target_cfg.resources_endpoint:
        queue.append("ops.resources")
    if has_log_hint and target_cfg.logs_endpoint:
        queue.append("ops.logs")
    if has_dep_hint and target_cfg.dependencies:
        queue.append("ops.dependencies")
    if has_cfg_hint and target_cfg.config_endpoint:
        queue.append("ops.config")

    for rule in lesson_rules:
        for probe_id in _LESSON_PROBE_HINTS.get(rule, ()):
            if probe_id not in queue:
                queue.append(probe_id)

    for probe_id in ("ops.dependencies", "ops.postgres", "ops.config", "ops.resources", "ops.logs"):
        if probe_id not in queue:
            queue.append(probe_id)

    available: list[str] = []
    for p in queue:
        if p == "ops.runtime" and target_cfg.runtime_diagnostics is not None or p == "ops.dependencies" and target_cfg.dependencies or p == "ops.postgres" and target_cfg.postgres_service or p == "ops.config" and target_cfg.config_endpoint or p == "ops.resources" and target_cfg.resources_endpoint or p == "ops.logs" and target_cfg.logs_endpoint:
            available.append(p)
    return available


async def _record_operational_assessment(
    session: AsyncSession,
    tenant_id: str,
    incident_id: UUID,
    step_no: int,
    evidence_ids: list[str],
    reason: str,
) -> DecisionAssessment | None:
    """Persist an immutable ABSTAINED DecisionAssessment (external execution stays disabled)."""
    canonical = json.dumps(evidence_ids, separators=(",", ":"), sort_keys=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    existing = await session.scalar(
        select(DecisionAssessment).where(
            DecisionAssessment.incident_id == incident_id,
            DecisionAssessment.step_no == step_no,
        )
    )
    if existing is not None:
        return existing if (
            existing.tenant_id == tenant_id and existing.evidence_digest == digest
            and existing.feature_version == CAUSAL_FEATURE_VERSION
            and existing.threshold_version == CAUSAL_THRESHOLD_VERSION
            and existing.reason == reason and existing.outcome == "ABSTAINED"
            and existing.risk_score == 100
        ) else None
    assessment = DecisionAssessment(
        id=uuid4(),
        tenant_id=tenant_id,
        incident_id=incident_id,
        step_no=step_no,
        feature_version=CAUSAL_FEATURE_VERSION,
        threshold_version=CAUSAL_THRESHOLD_VERSION,
        evidence_digest=digest,
        risk_score=100,
        reason=reason,
        outcome="ABSTAINED",
    )
    session.add(assessment)
    return assessment


async def _bound_operational_receipts(
    session: AsyncSession, tenant_id: str, incident_id: UUID, target_id: str,
    collected: dict[int, tuple[str, ProbeResult]],
) -> tuple[list[Evidence], list[str], list[str]]:
    """Admit only exact finalized ProbeCall/Evidence pairs returned by this run.

    No broad incident-evidence query: an orphan row, sibling target, unreturned
    observation, or changed persisted receipt cannot influence its assessment.
    """
    if not collected:
        return [], [], []
    found = (await session.execute(
        select(ProbeCall, Evidence).outerjoin(
            Evidence, and_(
                Evidence.id == ProbeCall.evidence_id,
                Evidence.tenant_id == tenant_id, Evidence.incident_id == incident_id,
                Evidence.target_id == target_id, Evidence.source_version == OPS_SOURCE_VERSION,
            ),
        ).where(ProbeCall.incident_id == incident_id, ProbeCall.step_no.in_(collected))
    )).all()
    by_step = {call.step_no: (call, row) for call, row in found}
    rows: list[Evidence] = []
    receipt_ids: list[str] = []
    rejected: list[str] = []
    seen: set[UUID] = set()
    for step, (catalog, returned) in sorted(collected.items()):
        call, row = by_step.get(step, (None, None))
        token = str(returned.evidence_id) if returned.evidence_id is not None else f"step:{step}"
        if (call is None or call.catalog_id != catalog or call.outcome != returned.outcome
                or call.evidence_id != returned.evidence_id):
            rejected.append(token)
            continue
        if returned.outcome == "DENIED" and returned.evidence_id is None:
            continue  # Explicit terminal denial carries no evidence.
        if (row is None or returned.evidence_id is None or returned.evidence_id in seen
                or returned.outcome not in {"OK", "UNAVAILABLE"}
                or row.source != catalog or row.classification != "INTERNAL"
                or row.validity != ("VALID" if returned.outcome == "OK" else "INVALID")
                or row.redacted_excerpt != returned.excerpt):
            rejected.append(token)
            continue
        seen.add(returned.evidence_id)
        rows.append(row)
        receipt_ids.append(token)
    # Preserve the prior deterministic observation ordering independently of
    # the step-ordered evidence roster stored in the ContextManifest.
    rows.sort(key=lambda row: (utc(row.captured_at), str(row.id)))
    return rows, receipt_ids, rejected


async def inspect_operational_incident(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    incident_id: UUID,
    *,
    strategy: Literal["CAUSAL_OPERATIONAL", "ADAPTIVE", "FIXED_RUNBOOK"] = "CAUSAL_OPERATIONAL",
    allow_memory: bool = True,
    expected_target_revision: str | None = None,
) -> str:
    """Governed read-only operational investigation through probe gateway + causal engine.

    Always returns `"ABSTAINED"` so `IncidentWorkflow` moves the incident to `NEEDS_REVIEW`
    with persisted hypotheses, evidence, context manifest, and read-only recommendations.
    Never creates an `IncidentPlan` for external execution or calls any effect adapter.
    """
    started = time.perf_counter()
    max_probes = get_settings().max_probe_calls_per_incident
    if strategy == "FIXED_RUNBOOK":
        allow_memory = False

    # R07: Deterministic recovery of any abandoned RESERVED probe leases before continuing.
    await recover_abandoned_reservations(sessions, tenant_id, incident_id)

    async with sessions() as session:
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id)
        )
        if incident is None:
            return "ABSTAINED"
        # R06 / R07: If cancelled/closed OR already published a terminal investigation step,
        # never issue new probes or publish duplicate authoritative results.
        existing_step = await session.scalar(
            select(HypothesisStep.id).where(HypothesisStep.incident_id == incident_id).limit(1)
        )
        if existing_step is not None or incident.status_projection in BLOCKED_INCIDENT_STATES:
            return "ABSTAINED"
        target_id = incident.target_id
        existing_calls = list((await session.scalars(
            select(ProbeCall).where(ProbeCall.incident_id == incident_id).order_by(ProbeCall.step_no)
        )).all())
        lesson_ids: list[str] = []
        lesson_rules: list[str] = []
        memory_mode = "NO_MEMORY_CONTROL"
        if allow_memory:
            from backend.memory.lessons import retrieve_active_lessons

            active_lessons = await retrieve_active_lessons(session, tenant_id, target_id, limit=4)
            lesson_ids = [str(item.id) for item in active_lessons]
            lesson_rules = [item.rule_id for item in active_lessons]
            memory_mode = "VALIDATED_LESSONS" if lesson_ids else "NO_MEMORY"

    target_cfg = get_operational_target(tenant_id, target_id)
    if (target_cfg is None or target_cfg.tenant_id != tenant_id or target_cfg.target_id != target_id
            or (expected_target_revision is not None and target_cfg.revision != expected_target_revision)):
        async with sessions() as session, session.begin():
            inc_check = await session.scalar(
                select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id).with_for_update()
            )
            if (inc_check is not None and inc_check.target_id == target_id
                    and inc_check.status_projection not in BLOCKED_INCIDENT_STATES
                    and await session.scalar(
                        select(HypothesisStep.id).where(HypothesisStep.incident_id == incident_id).limit(1)
                    ) is None):
                await _record_operational_assessment(
                    session, tenant_id, incident_id, 1, [], "TOOL_UNAVAILABLE",
                )
        return "ABSTAINED"

    collected: dict[int, tuple[str, ProbeResult]] = {}
    last_probe_id = "ops.health"
    step_no = 0
    probe_denied = False
    target_changed = False
    health_res = None

    # Replay any already-recorded steps deterministically (R07) before issuing new probes.
    already_probed: set[str] = set()
    for call in existing_calls:
        try:
            res = await invoke_operational_probe(
                sessions, tenant_id, incident_id, call.step_no, call.catalog_id, target_cfg,
            )
        except ProbeDenied as exc:
            if "registration changed" in str(exc):
                target_changed = True
            else:
                probe_denied = True
            break
        step_no = call.step_no
        last_probe_id = call.catalog_id
        already_probed.add(call.catalog_id)
        if call.catalog_id == "ops.health":
            health_res = res
        collected[call.step_no] = (call.catalog_id, res)
        if res.outcome == "DENIED":
            probe_denied = True
            break

    # Step 1: Always probe ops.health first if not already recorded.
    if not probe_denied and not target_changed and step_no == 0:
        try:
            step_no = 1
            health_res = await invoke_operational_probe(
                sessions, tenant_id, incident_id, 1, "ops.health", target_cfg,
            )
            already_probed.add("ops.health")
        except ProbeDenied as exc:
            if "registration changed" in str(exc):
                target_changed = True
            else:
                probe_denied = True
            health_res = None
        if health_res is not None:
            collected[1] = ("ops.health", health_res)
        if health_res is not None and health_res.outcome == "DENIED":
            probe_denied = True

    requested_witnesses: set[str] = set()
    observed_witnesses: set[str] = set()
    relevant_runtime = False
    functional_trial_observed = False
    queue_trial_observed = False

    # The registry supplies possible paths for scheduling only. The analyzer
    # still needs a separately bound, fresh topology receipt before using edges.
    registered_dependencies: dict[str, set[str]] = {}
    for caller, dependency in target_cfg.dependencies:
        registered_dependencies.setdefault(caller, set()).add(dependency)

    def _awaiting_topology(rep: InvestigationReport) -> bool:
        if "service_dependencies" in observed_witnesses or not registered_dependencies:
            return False
        roots = {rc["service"] for rc in rep.root_causes}
        for rc in rep.root_causes:
            caller = rc["service"]
            if rc["fault_class"] != "application_failure":
                continue
            # A generic caller may be only a symptom of a different candidate
            # farther downstream. Bound traversal by the finite registered graph.
            todo = [caller]
            visited = {caller}
            while todo:
                for dependency in registered_dependencies.get(todo.pop(), ()):
                    if dependency in visited:
                        continue
                    if dependency in roots:
                        return True
                    visited.add(dependency)
                    todo.append(dependency)
        return False

    async def _evaluate_persisted(
        session: AsyncSession | None = None,
    ) -> tuple[InvestigationReport, list[str], bool, list[str], datetime]:
        if session is None:
            async with sessions() as read_session:
                return await _evaluate_persisted(read_session)
        nonlocal relevant_runtime, functional_trial_observed, queue_trial_observed
        now_utc = datetime.now(UTC)
        ev_rows, evidence_ids, rejected = await _bound_operational_receipts(
            session, tenant_id, incident_id, target_id, collected,
        )
        recs, corrupted = _evidence_rows_to_records(
            ev_rows, expected_revision=target_cfg.revision, expected_target_id=target_cfg.target_id,
            expected_target_config=target_cfg,
        )
        corrupted.extend(rejected)
        observed_witnesses.clear()
        if not corrupted:
            requested_witnesses.update(health_witnesses(recs, now_utc))
            observed_witnesses.update(
                r.source_kind for r in recs if r.freshness(now_utc) == "FRESH"
            )
        source = target_cfg.runtime_diagnostics
        def current_registered_measurement(probe: str, marker: str) -> bool:
            trials = [r for r in recs if r.source_id == probe]
            newest = max((r.ingested_at for r in trials), default=None)
            heads = [r for r in trials if r.ingested_at == newest]
            return (
                not corrupted and bool(heads)
                and len({r.sha256 for r in heads}) == 1
                and all(r.freshness(now_utc) == "FRESH" and r.payload.get(marker) is True for r in heads)
            )

        functional_trial_observed = current_registered_measurement("ops.runtime", "functional_observation_available")
        queue_trial_observed = current_registered_measurement("ops.resources", "queue_measurement_available")
        relevant_runtime = bool(source and any(
            r.source_kind == "service_health" and r.target_service == source.service
            and r.freshness(now_utc) == "FRESH"
            and r.payload.get("health_state") in {"DEGRADED", "UNREACHABLE"}
            for r in recs
        ))
        rep = analyze_operational_evidence(
            # Admission and probe time are not verified degradation onset.
            recs, now=now_utc, onset_time=None,
            runtime_diagnostics_service=source.service if source is not None else None,
            include_compositional_findings=bool(
                (source and (source.functional_contract or source.sqlite_operation_profile or source.postgres_operation_profile)) or target_cfg.resource_measurement_profile
                or target_cfg.config_measurement_profile
            ),
        )
        # A returned marker is insufficient unless it resolves to the current
        # incident's verified persisted timeout receipt.
        verified_timeout = bool(health_res is not None and health_res.evidence_id is not None
                                and any(r.evidence_id == str(health_res.evidence_id)
                                        and r.source_id == "ops.health"
                                        and r.source_kind == "service_health"
                                        and r.availability == "UNAVAILABLE"
                                        and r.payload.get("why") == "COLLECTION_TIMEOUT"
                                        for r in recs))
        return rep, corrupted, verified_timeout, evidence_ids, now_utc

    required_sqlite = bool(target_cfg.runtime_diagnostics and target_cfg.runtime_diagnostics.sqlite_operation_profile)
    required_trial = bool(target_cfg.runtime_diagnostics and target_cfg.runtime_diagnostics.functional_contract)
    required_postgres = bool(target_cfg.runtime_diagnostics and target_cfg.runtime_diagnostics.postgres_operation_profile)
    required_runtime = required_trial or required_sqlite or required_postgres
    required_queue = target_cfg.resource_measurement_profile is not None
    required_config = target_cfg.config_measurement_profile is not None
    timed_out_health = _health_collection_timed_out(health_res)
    if (not probe_denied and not target_changed and health_res is not None
            and (health_res.outcome == "OK" or timed_out_health)):
        interim_report, interim_corrupted, verified_timeout, _, _ = await _evaluate_persisted()
        # One high score must not suppress a different service's unresolved
        # clue. Only existing registered probes are eligible, including on resume.
        adaptive_queue = (_select_adaptive_queue(health_res.excerpt, target_cfg, lesson_rules)
                          if strategy != "FIXED_RUNBOOK" and not timed_out_health and not interim_corrupted else [])
        # Spend the same finite probe budget on fresh health-derived obligations
        # before discretionary runtime/memory hints. Stable partitioning preserves
        # the preexisting order when priorities tie and on no-obligation runs.
        def _prioritise(probes: list[str], rep: InvestigationReport) -> list[str]:
            awaiting_topology = _awaiting_topology(rep)

            def priority(probe: str) -> int:
                if ((required_runtime and probe == "ops.runtime") or (required_queue and probe == "ops.resources")
                        or (required_config and probe == "ops.config")):
                    return -1
                if OPS_KIND.get(probe) in requested_witnesses:
                    return 0
                if awaiting_topology:
                    # Never displace an actively degraded service's direct
                    # runtime witness with a graph that cannot verify its fault.
                    if probe == "ops.runtime" and relevant_runtime:
                        return 1
                    if probe == "ops.dependencies":
                        return 2
                return 3

            return sorted(probes, key=priority)

        def _witnesses_observed() -> bool:
            # Available registered witnesses must have *usable* observations;
            # a failed or stale read still consumes budget but discharges nothing.
            required = {OPS_KIND[p] for p in adaptive_queue if OPS_KIND.get(p) in requested_witnesses}
            return required.issubset(observed_witnesses)
        healthy_early_stop = (
            strategy != "FIXED_RUNBOOK"
            and interim_report.decision == "NO_FAULT_CONFIRMED"
            and not required_runtime and not required_queue and not required_config
            and interim_report.evidence_summary["stale"] == 0
            and interim_report.evidence_summary["unavailable"] == 0
        )
        stale_early_stop = (
            strategy != "FIXED_RUNBOOK"
            and "ALL_EVIDENCE_STALE" in interim_report.abstention_reasons
        )
        def _report_ready(rep: InvestigationReport) -> bool:
            if (
                rep.decision != "RECOMMEND_RECOVERY"
                or _incident_scope_incomplete(rep)
                or (required_runtime and "ops.runtime" not in already_probed)
                or (required_queue and "ops.resources" not in already_probed)
                or (required_config and "ops.config" not in already_probed)
                or (target_cfg.dependencies and not rep.dependency_edges)
                or not _witnesses_observed()
            ):
                return False
            if not rep.root_causes or not all(rc["fault_class"] != "application_failure" for rc in rep.root_causes):
                return False
            return not any(h.role in {"SYMPTOM", "INSUFFICIENT_EVIDENCE"} for h in rep.hypotheses)

        already_sufficient = (
            strategy != "FIXED_RUNBOOK"
            and step_no >= 2
            and _report_ready(interim_report)
        )

        if timed_out_health:
            # An unavailable health observation is not evidence of service failure.
            # Query at most the independently registered read-only runtime witness,
            # only if the persisted evidence passed provenance checks. Its result
            # alone cannot confirm a process/schema fault. The normal gateway still
            # enforces tenant, revision, consent, capability, budget and cancellation.
            next_probes = (["ops.runtime"] if verified_timeout and not interim_corrupted
                           and target_cfg.runtime_diagnostics is not None
                           and "ops.runtime" not in already_probed else [])
        elif not interim_corrupted and not healthy_early_stop and not stale_early_stop and not already_sufficient:
            if strategy == "FIXED_RUNBOOK":
                order = FIXED_OPS_PROBE_ORDER[1:]
                if required_config:
                    order = ("ops.config", *(p for p in order if p != "ops.config"))
                if required_queue:
                    order = ("ops.resources", *(p for p in order if p != "ops.resources"))
                if target_cfg.runtime_diagnostics is not None:
                    order = ("ops.runtime", *order)
                next_probes = [p for p in order if p not in already_probed]
            else:
                next_probes = [p for p in adaptive_queue if p not in already_probed]
        else:
            next_probes = []

        cur_report = interim_report
        while next_probes and step_no < max_probes:
            if strategy != "FIXED_RUNBOOK" and not timed_out_health:
                next_probes = _prioritise(next_probes, cur_report)
            probe_id = next_probes.pop(0)
            next_step = step_no + 1
            try:
                res = await invoke_operational_probe(
                    sessions, tenant_id, incident_id, next_step, probe_id, target_cfg,
                )
            except ProbeDenied as exc:
                if "registration changed" in str(exc):
                    target_changed = True
                elif "no longer investigable" in str(exc):
                    return "ABSTAINED"
                else:
                    probe_denied = True
                break
            step_no = next_step
            last_probe_id = probe_id
            already_probed.add(probe_id)
            collected[next_step] = (probe_id, res)
            if res.outcome == "DENIED":
                probe_denied = True
                break
            if strategy != "FIXED_RUNBOOK":
                cur_report, current_corrupted, _, _, _ = await _evaluate_persisted()
                if current_corrupted:
                    break
                if step_no >= 2 and _report_ready(cur_report):
                    break

    final_step_no = max(1, step_no)
    async with sessions() as session, session.begin():
        inc_row = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.tenant_id == tenant_id).with_for_update()
        )
        # R06: Cancelled or already-closed incidents cannot acquire new authoritative results.
        if (inc_row is None or inc_row.target_id != target_id
                or inc_row.status_projection in BLOCKED_INCIDENT_STATES):
            return "ABSTAINED"
        # Serialize with other publishers; the initial check predates collection.
        existing_step = await session.scalar(
            select(HypothesisStep.id).where(HypothesisStep.incident_id == incident_id).limit(1)
        )
        if existing_step is not None:
            return "ABSTAINED"
        # Re-verify lesson consent before recording ContextManifest.
        if lesson_ids:
            from backend.memory.lessons import retrieve_active_lessons

            still_active = {str(item.id) for item in await retrieve_active_lessons(session, tenant_id, target_id, limit=4)}
            lesson_ids = [lid for lid in lesson_ids if lid in still_active]
            if not lesson_ids:
                memory_mode = "NO_MEMORY"

        final_report, corrupted, _, collected_evidence_ids, evaluated_at = await _evaluate_persisted(session)
        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        # Re-read registry after the locked incident/consent and evidence checks.
        current_target = get_operational_target(tenant_id, target_id)
        if current_target != target_cfg:
            target_changed = True

        topology_missing = _awaiting_topology(final_report)
        actionable_roots = _actionable_report_roots(final_report)
        if target_changed:
            assessment_reason = "TARGET_CONFIG_CHANGED"
            step_decision = "ABSTAINED_TARGET_CHANGED"
        elif corrupted:
            assessment_reason = "HASH_MISMATCH"
            step_decision = "ABSTAINED_CORRUPTED"
        elif probe_denied:
            assessment_reason = "TOOL_BLOCKED"
            step_decision = "ABSTAINED_TOOL_BLOCKED"
        elif "ALL_EVIDENCE_STALE" in final_report.abstention_reasons or "STALE_PRIMARY_TELEMETRY" in final_report.abstention_reasons:
            assessment_reason = "STALE_EVIDENCE"
            step_decision = "ABSTAINED_STALE"
        elif (((required_trial and not functional_trial_observed) or (required_queue and not queue_trial_observed)
               or required_sqlite or required_postgres or required_config)
                and final_report.decision == "NO_FAULT_CONFIRMED"):
            # A terminal database success or the match of one loaded revision
            # cannot establish whole-incident health.
            assessment_reason = "INSUFFICIENT_EVIDENCE"
            step_decision = "ABSTAINED_INSUFFICIENT_EVIDENCE"
        elif final_report.decision == "NO_FAULT_CONFIRMED":
            assessment_reason = "TARGET_ALREADY_HEALTHY"
            step_decision = "ABSTAINED_NO_FAILURE"
        elif topology_missing:
            # Budget exhaustion or a failed graph read cannot certify that
            # connected generic and downstream symptoms are independent roots.
            assessment_reason = "INSUFFICIENT_EVIDENCE"
            step_decision = "ABSTAINED_INSUFFICIENT_EVIDENCE"
        elif final_report.decision == "RECOMMEND_RECOVERY" and actionable_roots:
            assessment_reason = "READ_ONLY_RECOMMENDATION"
            step_decision = "CAUSAL_RECOMMENDATION_READY"
        else:
            assessment_reason = "INSUFFICIENT_EVIDENCE"
            step_decision = "ABSTAINED_INSUFFICIENT_EVIDENCE"

        # R09: Recommendations are strictly tied to a consistent, valid, non-abstained assessment.
        allow_recommendations = assessment_reason == "READ_ONLY_RECOMMENDATION"
        hypotheses_json = _report_to_workbench_hypotheses(
            final_report, target_id=target_id, allow_recommendations=allow_recommendations,
            assessment_invalidated=topology_missing or assessment_reason in {
                "TARGET_CONFIG_CHANGED", "HASH_MISMATCH", "TOOL_BLOCKED", "STALE_EVIDENCE",
            },
        )
        cause_scores = (
            {
                rc["fault_class"]: int(min(100, round(rc["ordinal_score"] * 10)))
                for rc in actionable_roots
            }
            if allow_recommendations
            else {}
        )
        assessment = await _record_operational_assessment(
            session, tenant_id, incident_id, final_step_no, collected_evidence_ids, assessment_reason,
        )
        if assessment is None:
            # Never pair a new causal claim with a different immutable assessment.
            return "ABSTAINED"
        await _write_step_tx(
            session,
            incident_id,
            final_step_no,
            collected_evidence_ids,
            step_decision,
            cause_scores,
            last_probe_id,
            model_id=CAUSAL_MODEL_ID,
            prompt_version="causal-v1",
            tenant_id=tenant_id,
            competing_hypotheses=hypotheses_json,
            historical_evidence_admission=build_historical_admission_receipt(
                final_report.evidence_summary.get("evidence_admission_ledger"), evaluated_at,
            ),
            elapsed_ms=elapsed_ms,
            lesson_ids=lesson_ids,
            memory_mode=memory_mode,
            incident_verified=True,
        )

    # Always hand off to human review (`NEEDS_REVIEW`); external execution remains disabled.
    return "ABSTAINED"


def build_runtime_enrichment_summary(
    report: InvestigationReport,
    *,
    tenant_id: str,
    incident_id: str,
    enable_g10_enrichment: bool = False,
    scm_inputs: dict[str, Any] | None = None,
    scm_mode: Literal["off", "bma_conformal", "bma_student_t"] = "off",
    confidence_calibrator: Any = None,
    enable_tier2_shadow: bool = False,
    tier2_timeout_s: float = 2.0,
) -> dict[str, Any]:
    """Opt-in, feature-gated Genesis X/XI runtime envelope (non-executing, fail-closed).

    Default `enable_g10_enrichment=False`, `scm_mode="off"`, and `enable_tier2_shadow=False`
    keep incumbent runtime paths completely unchanged. When opted in, attaches common-cause
    geometry, optional Student-t BMA Woodbury-GLS SCM diagnostics (with confounded-root
    suppression), optional isolated Tier 2 shadow diagnostics (never authoritative), leaf-first
    recovery plan digest (`auto_execute=False`), and fail-closed confidence status without
    ever promoting models or dispatching mutations.
    """
    if scm_mode not in ("off", "bma_conformal", "bma_student_t"):
        raise ValueError(f"unsupported scm_mode: {scm_mode}")
    if type(enable_tier2_shadow) is not bool:
        raise ValueError("enable_tier2_shadow must be boolean")
    if not enable_g10_enrichment and scm_mode == "off" and not enable_tier2_shadow:
        return {"enabled": False, "auto_execute": False, "promotion_eligible": False}
    from backend.investigator.calibration import safe_calibrated_confidence
    from backend.investigator.latent_discovery import classify_common_cause_structure
    from backend.investigator.recovery_planner import build_recovery_plan

    out: dict[str, Any] = {"enabled": True, "auto_execute": False, "promotion_eligible": False}
    if scm_mode != "off" and scm_inputs is not None:
        import numpy as np

        from backend.investigator.scm_solver import localize_scm, summarize_scm_diagnostics

        try:
            if not isinstance(scm_inputs, dict):
                raise TypeError("scm_inputs must be a dict")
            raw_alpha = scm_inputs.get("alpha", 0.025)
            if type(raw_alpha) not in (int, float) or not math.isfinite(raw_alpha):
                raise ValueError("alpha must be a finite real number")
            scm_res = localize_scm(
                scm_inputs["fit"],
                scm_inputs["calibration"],
                scm_inputs["observed"],
                scm_inputs["edges"],
                mode=scm_mode,
                alpha=float(raw_alpha),
                suppress_confounded_roots=True,
                fitted=scm_inputs.get("fitted"),
                cal_scores_cached=scm_inputs.get("cal_scores_cached"),
            )
            out["scm_diagnostics"] = summarize_scm_diagnostics(scm_res)
        except (KeyError, ValueError, TypeError, AttributeError, np.linalg.LinAlgError, FloatingPointError) as exc:
            # Failure isolation: never fail the governed incident review path on optional SCM enrichment.
            out["scm_diagnostics"] = {"status": "FALLBACK_ERROR", "reason": str(exc)}

    if enable_g10_enrichment:
        typed = {
            rc["service"]: rc["fault_class"]
            for rc in report.root_causes
            if rc["fault_class"] != "application_failure"
        }
        degraded = sorted({
            h.service for h in report.hypotheses
            if h.role in {"ROOT_CAUSE", "SYMPTOM", "INSUFFICIENT_EVIDENCE"}
        })
        cc = classify_common_cause_structure(
            degraded_services=degraded,
            typed_local_faults=typed,
            healthy_services=set(),
            dependency_edges=[tuple(e) for e in report.dependency_edges],
        )
        plan = build_recovery_plan(report, tenant_id=tenant_id, incident_id=incident_id)
        top_score = max((rc["ordinal_score"] for rc in report.root_causes), default=0.0)
        conf = safe_calibrated_confidence(
            top_score,
            confidence_calibrator,
            has_stale="STALE_PRIMARY_TELEMETRY" in report.abstention_reasons or "ALL_EVIDENCE_STALE" in report.abstention_reasons,
            has_contradiction="CONFLICTING_DIRECT_MEASUREMENTS" in report.abstention_reasons,
            has_corrupted="CORRUPTED_EVIDENCE_DIGEST" in report.abstention_reasons,
        )
        out.update({
            "common_cause_structure": cc,
            "recovery_plan_id": plan.plan_id,
            "recovery_plan_decision": plan.decision,
            "recovery_plan_sha256": plan.plan_sha256,
            "recovery_step_order": [s.target_service for s in plan.steps],
            "calibrated_confidence": conf,
        })
    if enable_tier2_shadow:
        from backend.investigator.tiered_runtime import run_tier2_shadow_only

        out["tier2_shadow"] = run_tier2_shadow_only(
            scm_inputs=scm_inputs,
            timeout_s=tier2_timeout_s,
        )
    return out
