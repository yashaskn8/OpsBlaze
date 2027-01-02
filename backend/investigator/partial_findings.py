"""Compose narrowly scoped findings without inferring an exhaustive incident explanation.

All claims are conditional on the fidelity and service binding of admitted read-only
collectors. A receipt digest protects its payload, not the truth of its observation.
Neither these findings nor an empty findings list grant recovery authority.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt
from backend.investigator.local_measurements import (
    classify_explicit_legacy_config_point,
    classify_pinned_local_measurement,
)


class _Hypothesis(Protocol):
    @property
    def service(self) -> str: ...

    @property
    def fault_class(self) -> str: ...

    @property
    def role(self) -> str: ...


@dataclass(frozen=True)
class _Claim:
    fault: str
    observation: str
    # Effect is local to the measured item. It never describes the incident as a whole.
    effect: str | None = None


_KINDS = frozenset({"postgresql_observation", "resource_queue_metrics", "deployment_config_change",
                     "runtime_diagnostics", "service_health"})


def _number(v: object, *, maximum: float = math.inf) -> bool:
    if type(v) not in (int, float):
        return False
    try:
        return math.isfinite(v) and 0 <= v <= maximum
    except OverflowError:
        return False


def _postgres(p: Mapping[str, Any]) -> _Claim | None:
    if p.get("reachable") is not True or p.get("contended") is False:
        return None
    counts = [p.get(k) for k in ("lock_waiting_queries", "ungranted_locks")]
    if any(v is not None and (type(v) is not int or v < 0) for v in counts):
        return None
    if counts[0]:
        return _Claim("database_contention", "database_queries_waiting_on_lock",
                      "lock_acquisition_delays_observed_database_work")
    if counts[1]:
        return _Claim("database_contention", "database_lock_request_not_granted",
                      "lock_acquisition_delays_observed_database_work")
    if p.get("contended") is True:
        return _Claim("database_contention", "collector_reports_contention_unspecified_scope")
    return None


def _queue(p: Mapping[str, Any]) -> _Claim | None:
    if p.get("saturated") is not True:
        return None
    utils = [p.get(k) for k in ("cpu_utilization", "memory_utilization", "pool_utilization")]
    depth, wait = p.get("queue_depth"), p.get("queue_wait_ms")
    if (any(v is not None and not _number(v, maximum=1) for v in utils)
            or depth is not None and (type(depth) is not int or depth < 0)
            or wait is not None and not _number(wait)):
        return None
    if (wait is not None and wait > 0
            and (any(u is not None and u >= .85 for u in utils)
                 or depth is not None and depth >= 50 or wait >= 2000)):
        # This is the time actually spent waiting, not a claim that e.g. CPU caused it.
        return _Claim("resource_pressure", "queue_wait_and_threshold_crossing",
                      "queueing_contributes_measured_wait_at_this_resource")
    return _Claim("resource_pressure", "collector_reports_saturation")


def _claim(row: Receipt) -> _Claim | None:
    p = row.payload
    # The local composition lane must not reinterpret validated scoped
    # counters with the older generic threshold heuristics. In particular a
    # malformed point, shared cluster pressure, or recovered enqueue is not
    # an independently supported local terminal fault.
    scoped = classify_pinned_local_measurement(row)
    if scoped is not None:
        if scoped.status != "POSITIVE":
            return None
        if row.source_kind == "resource_queue_metrics":
            return _Claim(scoped.fault_class, scoped.scope,
                          "queueing_contributes_measured_wait_at_this_resource")
        if row.source_kind == "deployment_config_change":
            # The registry pins expected and observed loaded revisions, not
            # an incident intervention or measured effect of that mismatch.
            return _Claim(scoped.fault_class, scoped.scope)
        # Positive database scope guarantees a local lock wait or an ungranted
        # local lock. Keep the existing precise observed-effect vocabulary.
        return _postgres(p)
    if row.source_kind == "postgresql_observation":
        return _postgres(p)
    if row.source_kind == "resource_queue_metrics":
        return _queue(p)
    if row.source_kind == "deployment_config_change" and p.get("config_mismatch") is True:
        return _Claim("configuration_mismatch", "collector_reports_configuration_mismatch")
    if row.source_kind == "runtime_diagnostics":
        if p.get("process_running") is False:
            return _Claim("service_process_stopped", "inspected_process_not_running")
        engine = p.get("database_engine")
        if p.get("schema_present") is False and engine in ("sqlite", "postgres"):
            return _Claim(engine + "_schema", "inspected_schema_absent")
    if row.source_kind == "service_health":
        code = p.get("status_code")
        if type(code) is int and 500 <= code <= 599 and p.get("healthy") is False and not p.get("transport_error"):
            return _Claim("unknown_degradation", "health_probe_returned_server_error")
    return None


def _current_witnesses(valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime):
    """Use current heads per source; an unavailable, ambiguous or conflicting head is a barrier."""
    admitted = {id(row) for row in valid}
    groups: dict[tuple[str, str], dict[str, list[Receipt]]] = defaultdict(lambda: defaultdict(list))
    history: dict[tuple[str, str, str], list[Receipt]] = defaultdict(list)
    blocked: set[tuple[str, str]] = set()
    for row in original:
        if not isinstance(row, Receipt) or not isinstance(row.source_kind, str) or row.source_kind not in _KINDS:
            continue
        if not isinstance(row.target_service, str):
            continue
        key = (row.target_service, row.source_kind)
        if (not isinstance(row.source_id, str) or not isinstance(row.observed_at, datetime)
                or row.observed_at.tzinfo is None or row.observed_at.utcoffset() is None):
            blocked.add(key)
            continue
        history[(*key, row.source_id)].append(row)
        stream = groups[key][row.source_id]
        if not stream or row.observed_at > stream[0].observed_at:
            stream[:] = [row]
        elif row.observed_at == stream[0].observed_at:
            stream.append(row)
    for key, streams in sorted(groups.items()):
        if key in blocked:
            continue
        heads = [r for scoped in streams.values() for r in scoped]
        if any(id(r) not in admitted or not r.observed_at <= r.ingested_at <= now for r in heads):
            continue
        if len({r.target_version for r in heads}) != 1:
            continue
        # A newer collection failure with a cached older sample timestamp
        # is still a current barrier for explicitly scoped measurements.
        # Coherent delayed measurements of the same pinned revision are
        # historical and must not replace the latest observed sample.
        scope_blocked = False
        for source, current in streams.items():
            # The same rule applies to an explicit legacy named config
            # comparison; Boolean-only legacy hints are still unchanged.
            if not any(classify_pinned_local_measurement(row) is not None
                       or classify_explicit_legacy_config_point(row) is not None
                       for row in current):
                continue
            latest_delivery = max(row.ingested_at for row in current)
            identity = {(row.source_version, row.target_version) for row in current}
            current_ids = {id(row) for row in current}
            for old in history[(*key, source)]:
                if id(old) in current_ids:
                    continue
                stamp = old.ingested_at
                if (not isinstance(stamp, datetime) or stamp.tzinfo is None
                        or stamp.utcoffset() is None or not old.observed_at <= stamp <= now):
                    scope_blocked = True
                    break
                if stamp >= latest_delivery:
                    measured = classify_pinned_local_measurement(old) if id(old) in admitted else None
                    explicit_legacy = classify_explicit_legacy_config_point(old) if id(old) in admitted else None
                    coherent = ((measured is not None and measured.status in {"POSITIVE", "NEGATIVE"})
                                or explicit_legacy in {"positive", "negative"})
                    if (not coherent or (old.source_version, old.target_version) not in identity):
                        scope_blocked = True
                        break
            if scope_blocked:
                break
        if scope_blocked:
            continue
        claims = {_claim(r) for r in heads}
        if len(claims) == 1 and None not in claims:
            yield key, claims.pop(), sorted({r.evidence_id for r in heads})



_MAX_TRIALS = 64
_MAX_GROUPS = 16
_MAX_ATTEMPTS = 8
_MISSING = object()


def _name(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 128
            and value.isprintable() and value == value.strip())


def _scalar(value: object) -> bool:
    return (value is None or type(value) in (bool, int)
            or type(value) is float and math.isfinite(value)
            or isinstance(value, str) and len(value) <= 256)


def _identity(value: Any) -> tuple[str, Any]:
    # Distinguish booleans from numbers. Compare integer/float values directly:
    # float conversion would hide long integer differences.
    if type(value) in (int, float):
        return "number", value
    return type(value).__name__, value


@dataclass(frozen=True)
class _Functional:
    operation: str
    expected: tuple[str, Any]
    actual: tuple[str, Any]

    @property
    def matches(self) -> bool:
        return self.expected == self.actual


@dataclass(frozen=True)
class _Execution:
    operation: str
    outcome: str
    exception: str | None
    groups: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]

    @property
    def child_failed(self) -> bool:
        return any(attempts[-1][1] == "FAILED" for _, _, attempts in self.groups)

    @property
    def retried_successfully(self) -> bool:
        return any(len(attempts) > 1 and attempts[-1][1] == "RETURNED" for _, _, attempts in self.groups)


def _functional_payload(p: Mapping[str, Any]) -> dict[str, _Functional] | None:
    rows = p.get("functional_observations")
    count, attempts, failures = (p.get(k) for k in (
        "completed_sample_count", "attempted_sample_count", "contract_failures",
    ))
    if (not isinstance(rows, list) or any(type(v) is not int for v in (count, attempts, failures))
            or not 0 <= failures <= count <= attempts <= _MAX_TRIALS
            or count != len(rows)):
        return None
    observations: dict[str, _Functional] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        tid, op = row.get("trial_id"), row.get("operation")
        expected, actual = row.get("expected", _MISSING), row.get("actual", _MISSING)
        if (not _name(tid) or not _name(op) or tid in observations
                or not _scalar(expected) or not _scalar(actual)):
            return None
        observations[tid] = _Functional(op, _identity(expected), _identity(actual))
    if failures != sum(not obs.matches for obs in observations.values()):
        return None
    # Some instrumentation repeats completed expected/actual scalars in its
    # execution rows. Duplicate aliases must not disagree with a trial record.
    executions = p.get("execution_observations")
    if isinstance(executions, list):
        for e in executions:
            if not isinstance(e, dict) or not _name(e.get("trial_id")):
                continue
            sample = observations.get(e["trial_id"])
            if sample is None:
                continue
            for key in ("expected", "actual"):
                if key in e and (not _scalar(e[key]) or _identity(e[key]) != getattr(sample, key)):
                    return None
    return observations


def _execution_payload(p: Mapping[str, Any], samples: Mapping[str, _Functional]) -> dict[str, _Execution] | None:
    rows = p.get("execution_observations")
    if not isinstance(rows, list) or len(rows) != p["attempted_sample_count"]:
        return None
    executions: dict[str, _Execution] = {}
    group_ids: set[str] = set()
    span_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        tid, op, outcome, exception = (row.get(k) for k in ("trial_id", "operation", "outcome", "exception_type"))
        groups = row.get("dependency_attempts")
        if (not _name(tid) or not _name(op) or tid in executions
                or outcome not in ("RETURNED", "EXCEPTION", "DEPENDENCY_FAILURE")
                or (outcome == "EXCEPTION") != _name(exception)
                or outcome != "EXCEPTION" and exception is not None
                or not isinstance(groups, list) or len(groups) > _MAX_GROUPS):
            return None
        normalized = []
        for group in groups:
            if not isinstance(group, dict):
                return None
            gid, child, attempts = (group.get(k) for k in ("call_id", "service", "attempts"))
            if (not _name(gid) or not _name(child) or gid in group_ids
                    or not isinstance(attempts, list) or not 1 <= len(attempts) <= _MAX_ATTEMPTS):
                return None
            group_ids.add(gid)
            normalized_attempts = []
            for idx, attempt in enumerate(attempts):
                if not isinstance(attempt, dict):
                    return None
                sid, result = attempt.get("span_id"), attempt.get("outcome")
                if (not _name(sid) or sid in span_ids or result not in ("FAILED", "RETURNED")
                        or result == "RETURNED" and idx != len(attempts) - 1):
                    return None
                span_ids.add(sid)
                normalized_attempts.append((sid, result))
            normalized.append((gid, child, tuple(normalized_attempts)))
        e = _Execution(op, outcome, exception, tuple(sorted(normalized)))
        if outcome == "DEPENDENCY_FAILURE" and not e.child_failed:
            return None
        if outcome == "RETURNED" and (tid not in samples or samples[tid].operation != op):
            return None
        executions[tid] = e
    if set(samples) != {tid for tid, e in executions.items() if e.outcome == "RETURNED"}:
        return None
    return executions


def _functional_streams(
    valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime
):
    """Preserve the newest admitted head per service/source. No stale fallback."""
    admitted = {id(r) for r in valid}
    groups: dict[tuple[str, str], list[Receipt]] = defaultdict(list)
    blocked: set[tuple[str, str]] = set()
    for row in original:
        if (not isinstance(row, Receipt) or row.source_kind != "timeseries_metrics"
                or not isinstance(row.target_service, str) or not isinstance(row.source_id, str)):
            continue
        key = row.target_service, row.source_id
        if (not isinstance(row.observed_at, datetime) or row.observed_at.tzinfo is None
                or row.observed_at.utcoffset() is None):
            blocked.add(key)
            continue
        heads = groups[key]
        if not heads or row.observed_at > heads[0].observed_at:
            heads[:] = [row]
        elif row.observed_at == heads[0].observed_at:
            heads.append(row)
    for key, heads in sorted(groups.items()):
        if key in blocked or any(id(r) not in admitted or not r.observed_at <= r.ingested_at <= now for r in heads):
            continue
        if len({(r.sha256, r.target_version) for r in heads}) != 1:
            continue
        # Identical payloads/versions on a tied head represent one sample set.
        yield key[0], heads[0], {r.evidence_id for r in heads}


def _compose_functional_findings(
    valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    # Cross-observer disagreement about the same service-local trial invalidates
    # that trial, not every other independently sampled operation.
    contracts: dict[tuple[str, str], dict[tuple[Any, ...], set[str]]] = defaultdict(lambda: defaultdict(set))
    executions: dict[tuple[str, str], dict[tuple[Any, ...], set[str]]] = defaultdict(lambda: defaultdict(set))
    shared_spans: dict[str, set[tuple[str, str]]] = defaultdict(set)
    shared_groups: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for svc, row, refs in _functional_streams(valid, original, now):
        samples = _functional_payload(row.payload)
        if samples is None:
            continue
        for tid, sample in samples.items():
            contracts[(svc, tid)][(row.target_version, sample)].update(refs)
        observed = _execution_payload(row.payload, samples)
        if observed is not None:
            for tid, execution in observed.items():
                executions[(svc, tid)][(row.target_version, execution)].update(refs)
                for gid, _, attempts in execution.groups:
                    shared_groups[gid].add((svc, tid))
                    for sid, _ in attempts:
                        shared_spans[sid].add((svc, tid))

    observations, local = [], []
    for (svc, tid), alternatives in sorted(contracts.items()):
        if len(alternatives) != 1:
            continue
        (version, sample), refs = next(iter(alternatives.items()))
        if any(ev != version or execution.operation != sample.operation or execution.outcome != "RETURNED"
               for ev, execution in executions.get((svc, tid), {})):
            continue
        provenance = {"service": svc, "source_kind": "timeseries_metrics", "operation": sample.operation,
                      "scope": "observed_interface_trial", "trial_ids": [tid],
                      "supporting_evidence_ids": sorted(refs)}
        if not sample.matches:
            finding = {**provenance, "fault_class": "functional_contract_mismatch",
                       "effect": "returned_value_violates_supplied_equality_contract"}
            local.append(finding)
    for (svc, tid), alternatives in sorted(executions.items()):
        if len(alternatives) != 1:
            continue
        (version, execution), refs = next(iter(alternatives.items()))
        if any(len(shared_groups[gid]) != 1 or any(len(shared_spans[sid]) != 1 for sid, _ in attempts)
               for gid, _, attempts in execution.groups):
            continue
        provenance = {"service": svc, "source_kind": "timeseries_metrics",
                      "operation": execution.operation, "scope": "observed_interface_trial",
                      "trial_ids": [tid], "supporting_evidence_ids": sorted(refs)}
        matched = contracts.get((svc, tid), {})
        if execution.outcome == "EXCEPTION" and not execution.child_failed and not matched:
            # The invocation's terminal exception is observed even after
            # successful child calls. Those successful statuses say nothing
            # about the quality of returned data or the incident's origin.
            local.append({**provenance, "fault_class": "local_invocation_exception",
                          "effect": "local_invocation_terminated_by_observed_exception"})
        elif execution.outcome == "DEPENDENCY_FAILURE" and execution.child_failed and not matched:
            observations.append({**provenance, "fault_class": "unknown_degradation",
                                 "observation": "failed_invocation_with_failed_dependency_attempt"})
        elif execution.outcome == "RETURNED" and execution.retried_successfully and not execution.child_failed:
            if len(matched) != 1:
                continue
            (sample_version, sample), contract_refs = next(iter(matched.items()))
            if version == sample_version and sample.operation == execution.operation and sample.matches:
                observations.append({**provenance, "fault_class": "no_fault_claim",
                                     "supporting_evidence_ids": sorted(refs | contract_refs),
                                     "observation": "retry_succeeded_and_returned_value_satisfied_contract"})
    return observations, local


def compose_local_findings(
    valid: Sequence[Receipt],
    original: Sequence[Receipt],
    *,
    now: datetime,
    hypotheses: Sequence[_Hypothesis],
    relations: Sequence[dict[str, Any]],
    decision: str,
) -> dict[str, Any]:
    """Compose audit output only from the engine's validated, in-scope evidence population."""
    observations, local = [], []
    for (service, kind), claim, refs in _current_witnesses(valid, original, now):
        provenance = {"service": service, "fault_class": claim.fault, "source_kind": kind,
                      "supporting_evidence_ids": refs}
        observations.append({**provenance, "observation": claim.observation})
        if claim.effect is not None:
            local.append({**provenance, "scope": "measured_local_effect", "effect": claim.effect})
    functional_observations, functional_local = _compose_functional_findings(valid, original, now)
    observations.extend(functional_observations)
    local.extend(functional_local)
    possible = sorted({(h.service, h.fault_class) for h in hypotheses
                       if h.role in ("ROOT_CAUSE", "INSUFFICIENT_EVIDENCE")})
    unresolved = [r.copy() for r in relations if r.get("relation") in (
        "UNRESOLVED_SHARED_DEPENDENCY", "LATENT_COMMON_CAUSE_SUSPECTED", "UNRESOLVED_FEEDBACK_DIRECTION",
    )]
    # An ordinal recommendation and a healthy sample alike lack a closure proof.
    # There is no producer of whole-system completion witnesses in this interface.
    return {"schema_version": 1, "scope": "as_observed_assuming_collector_fidelity",
            "local_observations": observations, "supported_local_findings": local,
            "possible_additional_roots": [{"service": s, "fault_class": f} for s, f in possible],
            "unresolved_shared_causes": unresolved,
            "root_set_status": "INCOMPLETE" if decision == "ABSTAIN" else "NOT_ESTABLISHED",
            "complete_explanation": None}
