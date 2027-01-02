"""Prospectively declared local measurement obligations, not incident authority.

A declaration identifies the applicable measurement and source revision; it
never supplies a measured outcome. Every observation is a paid, admitted,
current receipt evaluated under its own contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from itertools import combinations

from backend.integer_contracts import replay_integer_contract
from backend.investigator import causal_engine as ce
from backend.investigator import direct_fault_evidence as direct
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.evidence_model import (
    EvidenceSourceKind,
    OperationalEvidenceRecord,
)
from backend.investigator.local_measurements import classify_pinned_local_measurement

ObservationCell = tuple[str, str, str, str | None, tuple[str, ...]]
ObservationRoster = Mapping[EvidenceSourceKind, tuple[ObservationCell, ...]]
TraceSource = tuple[str, str, str, str | None]
ObservationProofDependencies = tuple[
    tuple[EvidenceSourceKind, ObservationCell, TraceSource], ...
]
ROSTER_SCOPE = "prospectively_declared_current_local_measurements"
_SUPPORTED = {
    "service_health": frozenset({"transport_health"}),
    "resource_queue_metrics": frozenset({"queue_admission"}),
    "postgresql_observation": frozenset({"postgres_lock"}),
    "deployment_config_change": frozenset({"config_version"}),
    "timeseries_metrics": frozenset({"integer_operation", "sqlite_terminal"}),
    "runtime_diagnostics": frozenset(
        {"integer_operation", "sqlite_terminal", "postgres_terminal"}
    ),
}


def _name(value: object, limit: int = 128) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.isprintable()
        and value == value.strip()
    )


def validate_roster(
    value: ObservationRoster | None, required
) -> dict[EvidenceSourceKind, tuple[ObservationCell, ...]]:
    """Freeze bounded applicability before testing any operation."""
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not 1 <= len(value) <= len(_SUPPORTED):
        raise ValueError("expected a nonempty bounded observation_roster")
    out = {}
    bound_operations = set()
    for kind, cells in value.items():
        if (
            kind not in _SUPPORTED
            or type(cells) is not tuple
            or not 1 <= len(cells) <= 64
        ):
            raise ValueError("invalid observation kind or roster cells")
        for cell in cells:
            if type(cell) is not tuple or len(cell) != 5:
                raise ValueError(
                    "expected (service, source_id, source_version, target_version, measurement)"
                )
            service, source, version, target, measurement = cell
            if (
                not _name(service)
                or not _name(source)
                or not _name(version, 256)
                or target is not None
                and not _name(target, 256)
                or type(measurement) is not tuple
                or not measurement
                or not all(_name(v, 256) for v in measurement)
                or measurement[0] not in _SUPPORTED[kind]
            ):
                raise ValueError("invalid declared measurement or source")
            if len(measurement) != (
                2
                if measurement[0]
                in {"config_version", "sqlite_terminal", "postgres_terminal"}
                else 1
            ):
                raise ValueError("declared measurement parameters do not match scope")
            if kind == "runtime_diagnostics" and source != "ops.runtime":
                raise ValueError(
                    "runtime observation requires registered source identity"
                )
            if measurement[0] == "integer_operation":
                if not any(spec[0] == service for spec in required.get(kind, ())):
                    raise ValueError(
                        "integer_operation requires exact required_probes contracts for this service"
                    )
                bound_operations.add((kind, service))
        if len(set(cells)) != len(cells):
            raise ValueError("duplicate observation roster cell")
        out[kind] = tuple(cells)
    if sum(map(len, out.values())) > 128:
        raise ValueError("observation roster exceeds bounded cell limit")
    if any(
        (kind, spec[0]) not in bound_operations
        for kind, specs in required.items()
        for spec in specs
    ):
        raise ValueError(
            "every required operation must bind to an integer_operation roster cell"
        )
    return out


def validate_proof_dependencies(value: ObservationProofDependencies | None, roster):
    """Bind predeclared enclosing-source obligations to exact integer cells."""
    if value is None or type(value) is tuple and not value:
        return {}
    if type(value) is not tuple or not roster or len(value) > 128:
        raise ValueError("proof dependencies require a bounded declared roster")
    out = {}
    for entry in value:
        if type(entry) is not tuple or len(entry) != 3:
            raise ValueError("expected (kind, exact roster cell, trace source)")
        kind, cell, trace = entry
        if (
            not isinstance(kind, str)
            or kind not in roster
            or cell not in roster[kind]
            or cell[4] != ("integer_operation",)
        ):
            raise ValueError(
                "proof dependency must name a declared integer_operation cell"
            )
        if type(trace) is not tuple or len(trace) != 4:
            raise ValueError(
                "trace source must name service, source, source version and target version"
            )
        service, source, version, target = trace
        if (
            not _name(service)
            or not _name(source)
            or not _name(version, 256)
            or target is not None
            and not _name(target, 256)
        ):
            raise ValueError("invalid declared trace source identity")
        key = kind, cell
        if key in out:
            raise ValueError("duplicate declared proof dependency")
        out[key] = trace
    return out


def _current_trace_refs(source, records, admitted_ids, now):
    """A paid source epoch may contain multiple distinct captured requests.

    Unlike a scalar measurement head, distinct actual trace payloads can be
    collected together. Retain only the most recent exact source collection
    epoch, never previous epochs or missing/invalid revision fallbacks.
    The actual enclosing proof is independently checked by the trace verifier.
    """
    service, source_id, version, target = source
    stream = []
    for row in records:
        if (
            not isinstance(row, OperationalEvidenceRecord)
            or row.source_kind != "distributed_traces"
            or row.target_service != service
            or row.source_id != source_id
        ):
            continue
        if any(
            not isinstance(stamp, datetime)
            or stamp.tzinfo is None
            or stamp.utcoffset() is None
            for stamp in (row.observed_at, row.ingested_at)
        ):
            return set()
        if not row.observed_at <= row.ingested_at <= now:
            return set()
        stream.append(row)
    if not stream:
        return set()
    epoch = max(row.ingested_at for row in stream)
    heads = [row for row in stream if row.ingested_at == epoch]
    if any(
        id(row) not in admitted_ids
        or row.source_version != version
        or row.target_version != target
        for row in heads
    ):
        return set()
    return {row.evidence_id for row in heads}


def _current_heads(kind, cell, records, admitted_ids, now):
    """Newest exact scoped producer head; no fallback across missing revisions."""
    service, source, version, target, _ = cell
    heads = []
    stream = []
    for row in records:
        if (
            not isinstance(row, OperationalEvidenceRecord)
            or row.source_kind != kind
            or row.target_service != service
            or row.source_id != source
        ):
            continue
        if any(
            not isinstance(stamp, datetime)
            or stamp.tzinfo is None
            or stamp.utcoffset() is None
            for stamp in (row.observed_at, row.ingested_at)
        ):
            return ()
        if not row.observed_at <= row.ingested_at <= now:
            return ()
        stream.append(row)
        if not heads or row.observed_at > heads[0].observed_at:
            heads[:] = [row]
        elif row.observed_at == heads[0].observed_at:
            heads.append(row)
    if (
        not heads
        or any(
            id(row) not in admitted_ids
            or row.source_version != version
            or row.target_version != target
            for row in heads
        )
        or len({row.sha256 for row in heads}) != 1
    ):
        return ()
    # A newly ingested failed/malformed/wrong revision collection is a
    # current barrier even if it carries an older sample timestamp. A
    # coherent delayed old receipt from the exact same revision is merely
    # historical, and cannot replace the newer valid sample.
    latest_ingestion = max(row.ingested_at for row in heads)
    if any(
        row.ingested_at >= latest_ingestion
        and (
            id(row) not in admitted_ids
            or row.source_version != version
            or row.target_version != target
        )
        for row in stream
    ):
        return ()
    return tuple(heads)


def _matching_operation_trials(spec, service, trials, refs):
    _, operation, operator, operands = spec
    expected = replay_integer_contract(
        {"operator": operator, "operands": list(operands)}
    )
    for (svc, trial_id), (trial, supporting) in trials.items():
        sample = trial.sample
        if (
            svc != service
            or not refs.intersection(supporting)
            or sample is None
            or sample.operation != operation
            or trial.contract_identity != (operator, operands)
            or trial.execution.outcome != "RETURNED"
            or trial.execution.child_failed
            or type(sample.expected[1]) is not int
            or sample.expected[1] != expected
            or type(sample.actual[1]) is not int
        ):
            continue
        yield trial_id, trial, supporting


def _operation_result(spec, service, trials, refs, proof_refs=None):
    _, operation, operator, operands = spec
    expected = replay_integer_contract(
        {"operator": operator, "operands": list(operands)}
    )
    observed = []
    evidence = set()
    for trial_id, trial, supporting in _matching_operation_trials(
        spec, service, trials, refs
    ):
        if proof_refs is not None and (
            trial.enclosing is None or not proof_refs.intersection(supporting)
        ):
            continue
        observed.append({"trial_id": trial_id, "actual": trial.sample.actual[1]})
        evidence.update(supporting)
    mismatch = any(item["actual"] != expected for item in observed)
    return {
        "operation": operation,
        "operator": operator,
        "operands": list(operands),
        "expected": expected,
        "observed": observed,
        "status": "OBSERVED_MISMATCH"
        if mismatch
        else "OBSERVED_MATCH"
        if observed
        else "UNOBSERVED",
        "supporting_evidence_ids": sorted(evidence),
    }


def _compact_terminal_trace_consistent(key, seen, sites):
    """Reject contradictory wrappers for a registered terminal-only receipt."""
    observations = seen.get(key, set())
    containing = sites.get(key, [])
    return (
        len(observations) <= 1
        and all(outcome == "success" for _, outcome in observations)
        and len(containing) <= 1
        and all(
            site["outcome"] == "success" and not site["child_span_ids"]
            for site, _ in containing
        )
    )


def _postgres_terminal_result(
    result, head, refs, parsed, postgres, compact_scopes, seen, sites
):
    """Only the exact registered, current native invocation is in this scope.

    A RETURNED terminal event is a measured completion, not a proof of the
    correctness of its value or the absence of contention elsewhere. A known
    exception classification must be independently replayed by the shared
    native terminal witness checker, not merely copied from the marker.
    """
    p = head.payload
    tid = p.get("postgres_terminal_trial_id")
    operation = result["measurement"][1]
    service = result["service"]
    state = p.get("postgres_terminal_sqlstate")
    exception = p.get("postgres_terminal_exception_type")
    if (
        head.source_kind != "runtime_diagnostics"
        or head.source_id != "ops.runtime"
        or p.get("database_engine") != "postgres"
        or p.get("postgres_terminal_observation_available") is not True
        or not _name(tid)
        or p.get("postgres_terminal_operation") != operation
        or "postgres_terminal_sqlstate" not in p
        or "postgres_terminal_exception_type" not in p
        or len(compact_scopes.get(tid, ())) != 1
        or any(other != service for other, trial_id in parsed if trial_id == tid)
        or any(other != service for other, trial_id in seen if trial_id == tid)
    ):
        return result
    key = service, tid
    if p.get("postgres_terminal_outcome") == "RETURNED":
        if (
            state is not None
            or exception is not None
            or "execution_observations" in p
            or key in parsed
            or not _compact_terminal_trace_consistent(key, seen, sites)
        ):
            return result
        result.update(
            terminal_trials=[{"trial_id": tid, "status": "OBSERVED_MATCH"}],
            status="OBSERVED_MATCH",
            observation_complete=True,
            supporting_evidence_ids=sorted(refs),
        )
        return result
    if p.get("postgres_terminal_outcome") != "EXCEPTION":
        return result
    raw = p.get("execution_observations")
    # The registered operation profile describes a single actual invocation.
    # Explicit duplicated marker and native execution must agree exactly.
    if not isinstance(raw, list) or len(raw) != 1 or not isinstance(raw[0], dict):
        return result
    row = raw[0]
    current = parsed.get(key)
    if (
        row.get("trial_id") != tid
        or row.get("operation") != operation
        or row.get("outcome") != "EXCEPTION"
        or row.get("database_engine") != "postgres"
        or row.get("sqlstate") != state
        or row.get("exception_type") != exception
        or row.get("dependency_attempts") != []
        or current is None
        or not refs.intersection(current[1])
    ):
        return result
    witnesses = [
        witness
        for witness in postgres.get(service, ())
        if witness["trial_id"] == tid
        and witness["sqlstate"] == state
        and refs.intersection(witness["supporting_evidence_ids"])
    ]
    if len(witnesses) != 1:
        return result
    witness = witnesses[0]
    result.update(
        terminal_trials=[
            {
                "trial_id": tid,
                "status": "OBSERVED_MISMATCH",
                "fault_class": witness["fault_class"],
                "sqlstate": state,
            }
        ],
        status="OBSERVED_MISMATCH",
        observation_complete=True,
        supporting_evidence_ids=sorted(witness["supporting_evidence_ids"]),
        fault_class=witness["fault_class"],
    )
    return result


def _evaluate_cell(
    kind,
    cell,
    heads,
    required,
    parsed,
    verified,
    terminal_returns,
    sqlite,
    postgres,
    compact_scopes,
    postgres_compact_scopes,
    seen,
    sites,
    now,
    proof_refs=None,
):
    service, source, version, target, measurement = cell
    result = {
        "kind": kind,
        "service": service,
        "source_id": source,
        "source_version": version,
        "target_version": target,
        "measurement": list(measurement),
        "status": "UNOBSERVED",
        "observation_complete": False,
        "supporting_evidence_ids": [],
    }
    if not heads:
        return result
    head = heads[0]
    refs = {r.evidence_id for r in heads}
    name = measurement[0]
    mismatch = None
    if name == "transport_health":
        outcome = ce._health_outcome(head, now)
        if outcome in {"HEALTHY", "DEGRADED", "UNREACHABLE"}:
            mismatch = outcome != "HEALTHY"
            result["observation"] = outcome
            if mismatch:
                result["fault_class"] = "observed_transport_degradation"
    elif name in {"queue_admission", "postgres_lock"}:
        pinned = classify_pinned_local_measurement(head)
        if pinned is not None and pinned.status in {"POSITIVE", "NEGATIVE"}:
            mismatch = pinned.status == "POSITIVE"
            result["observation"] = pinned.scope
            if mismatch:
                result["fault_class"] = pinned.fault_class
    elif name == "config_version":
        expected = measurement[1]
        if {
            "config_measurement_available",
            "configuration_measurement_scope",
            "expected_loaded_revision",
            "observed_loaded_revision",
        }.intersection(head.payload):
            pinned = classify_pinned_local_measurement(head)
            actual = head.payload.get("observed_loaded_revision")
            if (
                source == "ops.config"
                and head.payload.get("config_measurement_available") is True
                and head.payload.get("expected_loaded_revision") == expected
                and _name(actual, 256)
                and pinned is not None
                and pinned.status in {"POSITIVE", "NEGATIVE"}
                and (pinned.status == "POSITIVE") == (actual != expected)
            ):
                mismatch = actual != expected
                result.update(expected=expected, actual=actual)
                if mismatch:
                    result["fault_class"] = "configuration_mismatch"
        else:
            actual = head.payload.get("observed_version")
            if (
                _name(actual, 256)
                and head.payload.get("expected_version") == expected
                and type(head.payload.get("config_mismatch")) is bool
                and head.payload["config_mismatch"] == (actual != expected)
            ):
                mismatch = actual != expected
                result.update(expected=expected, actual=actual)
                if mismatch:
                    result["fault_class"] = "configuration_mismatch"
    elif name == "integer_operation":
        operations = [
            _operation_result(spec, service, verified, refs, proof_refs)
            for spec in required[kind]
            if spec[0] == service
        ]
        complete = bool(operations) and all(
            op["status"] != "UNOBSERVED" for op in operations
        )
        mismatch = any(op["status"] == "OBSERVED_MISMATCH" for op in operations)
        result.update(
            operations=operations,
            status="OBSERVED_MISMATCH"
            if mismatch
            else "OBSERVED_MATCH"
            if complete
            else "UNOBSERVED",
            observation_complete=complete,
            supporting_evidence_ids=sorted(
                {ref for op in operations for ref in op["supporting_evidence_ids"]}
            ),
        )
        if mismatch:
            result["fault_class"] = "functional_contract_mismatch"
        return result
    elif name == "postgres_terminal":
        return _postgres_terminal_result(
            result, head, refs, parsed, postgres, postgres_compact_scopes, seen, sites
        )
    elif name == "sqlite_terminal":
        operation = measurement[1]
        if (
            kind == "runtime_diagnostics"
            and source == "ops.runtime"
            and head.payload.get("sqlite_terminal_observation_available") is True
            and _name(head.payload.get("sqlite_terminal_trial_id"))
            and len(compact_scopes.get(head.payload["sqlite_terminal_trial_id"], ()))
            == 1
            and head.payload.get("sqlite_terminal_operation") == operation
            and head.payload.get("sqlite_terminal_outcome") == "RETURNED"
            and head.payload.get("sqlite_terminal_code") is None
            and head.payload.get("sqlite_terminal_exception_type") is None
            and head.payload.get("database_engine") == "sqlite"
            and "sqlite_terminal_code" in head.payload
            and "sqlite_terminal_exception_type" in head.payload
            and "execution_observations" not in head.payload
            and _compact_terminal_trace_consistent(
                (service, head.payload["sqlite_terminal_trial_id"]),
                seen,
                sites,
            )
        ):
            # Registered read-only terminal profile, conditional on the
            # admitted collector and the exact declared source revision.
            # This is one completed invocation, not output correctness.
            result.update(
                terminal_trials=[
                    {
                        "trial_id": head.payload["sqlite_terminal_trial_id"],
                        "status": "OBSERVED_MATCH",
                    }
                ],
                status="OBSERVED_MATCH",
                observation_complete=True,
                supporting_evidence_ids=sorted(refs),
            )
            return result
        raw = head.payload.get("execution_observations")
        if not isinstance(raw, list):
            return result
        claimed = [
            r for r in raw if isinstance(r, dict) and r.get("operation") == operation
        ]
        checked = []
        evidence = set()
        for row in claimed:
            tid = row.get("trial_id")
            if not isinstance(tid, str) or row.get("database_engine") != "sqlite":
                continue
            key = service, tid
            parsed_trial = parsed.get(key)
            if parsed_trial is None or not refs.intersection(parsed_trial[1]):
                continue
            failures = [
                w
                for w in sqlite.get(service, ())
                if w["trial_id"] == tid
                and refs.intersection(w["supporting_evidence_ids"])
                and w["sqlite_errorcode"] == row.get("sqlite_errorcode")
            ]
            if failures:
                checked.append(
                    {
                        "trial_id": tid,
                        "status": "OBSERVED_MISMATCH",
                        "fault_class": failures[0]["fault_class"],
                        "sqlite_errorcode": failures[0]["sqlite_errorcode"],
                    }
                )
                evidence.update(failures[0]["supporting_evidence_ids"])
            elif (
                row.get("outcome") == "RETURNED"
                and (
                    row.get("sqlite_errorcode") is None
                    or type(row.get("sqlite_errorcode")) is int
                    and row["sqlite_errorcode"] == 0
                )
                and row.get("exception_type") is None
                and parsed_trial[0].execution.outcome == "RETURNED"
                and not parsed_trial[0].execution.child_failed
                and key in terminal_returns
                and refs.intersection(terminal_returns[key][1])
            ):
                checked.append({"trial_id": tid, "status": "OBSERVED_MATCH"})
                evidence.update(terminal_returns[key][1])
        complete = bool(claimed) and len(checked) == len(claimed)
        failures = [r for r in checked if r["status"] == "OBSERVED_MISMATCH"]
        result.update(
            terminal_trials=checked,
            status="OBSERVED_MISMATCH"
            if failures
            else "OBSERVED_MATCH"
            if complete
            else "UNOBSERVED",
            observation_complete=complete,
            supporting_evidence_ids=sorted(evidence),
        )
        if failures:
            result["fault_class"] = failures[0]["fault_class"]
        return result
    if mismatch is not None:
        result.update(
            status="OBSERVED_MISMATCH" if mismatch else "OBSERVED_MATCH",
            observation_complete=True,
            supporting_evidence_ids=sorted(refs),
        )
    return result


def assess_roster(report, roster, required, records, now, proof_dependencies=None):
    """Separate observed declared work from any ordinary incident diagnosis."""
    valid = classify_evidence_records(records, now).fresh_records
    ids = {id(row) for row in valid}
    origins = ce.infer_request_origins(valid, records, now=now)
    parsed = direct._current_trials(valid, records, now)
    verified = direct.verified_current_trials(
        valid, records, now=now, request_origins=origins
    )
    terminal_returns = direct.verified_terminal_return_trials(
        valid,
        records,
        now=now,
        request_origins=origins,
    )
    sqlite = direct.typed_sqlite_failures(
        valid, records, now=now, request_origins=origins
    )
    # Only run the new lane when declared; legacy roster outputs and costs
    # remain unchanged. PG compact IDs must not alias another native scope.
    postgres_declared = any(
        cell[4][0] == "postgres_terminal" for cells in roster.values() for cell in cells
    )
    postgres = (
        direct.typed_postgresql_failures(
            valid, records, now=now, request_origins=origins
        )
        if postgres_declared
        else {}
    )
    compact_scopes: dict[str, set[tuple[str, str, str | None]]] = {}
    postgres_compact_scopes: dict[str, set[tuple[str, str, str | None, str, str]]] = {}
    for row in valid:
        trial_id = row.payload.get("sqlite_terminal_trial_id")
        if (
            row.source_kind == "runtime_diagnostics"
            and row.source_id == "ops.runtime"
            and _name(trial_id)
        ):
            compact_scopes.setdefault(trial_id, set()).add(
                (row.target_service, row.source_id, row.target_version)
            )
        if (
            postgres_declared
            and row.source_kind == "runtime_diagnostics"
            and row.source_id == "ops.runtime"
        ):
            for engine in ("postgres", "sqlite"):
                identity = row.payload.get(f"{engine}_terminal_trial_id")
                if _name(identity):
                    postgres_compact_scopes.setdefault(identity, set()).add(
                        (
                            row.target_service,
                            row.source_id,
                            row.target_version,
                            row.source_version,
                            engine,
                        )
                    )
    seen, _ = direct._observed_trace_results(valid, now)
    traces, _ = (
        direct._complete_traces(valid, origins) if origins is not None else ({}, {})
    )
    sites = direct._trace_sites(traces)
    dependencies = proof_dependencies or {}
    cells = []
    for kind, declarations in sorted(roster.items()):
        for cell in declarations:
            trace_source = dependencies.get((kind, cell))
            proof_refs = (
                _current_trace_refs(trace_source, records, ids, now)
                if trace_source is not None
                else None
            )
            result = _evaluate_cell(
                kind,
                cell,
                _current_heads(kind, cell, records, ids, now),
                required,
                parsed,
                verified,
                terminal_returns,
                sqlite,
                postgres,
                compact_scopes,
                postgres_compact_scopes,
                seen,
                sites,
                now,
                proof_refs,
            )
            if trace_source is not None:
                result["declared_proof_dependency"] = {
                    "kind": "distributed_traces",
                    "target_service": trace_source[0],
                    "source_id": trace_source[1],
                    "source_version": trace_source[2],
                    "target_version": trace_source[3],
                    # A paid trace source alone does not meet the enclosing proof.
                    "verified": result["observation_complete"],
                }
            cells.append(result)
    complete = all(cell["observation_complete"] for cell in cells)
    findings = [cell for cell in cells if cell["status"] == "OBSERVED_MISMATCH"]
    # Retain ordinary root rows only when their source-bound positive
    # evidence also belongs to a declared measurement. Scope findings
    # remain available even when ordinary global diagnosis abstains.
    allowed: dict[tuple[str, str], set[str]] = {}
    for finding in findings:
        service = finding["service"]
        fault = finding.get("fault_class")
        if fault == "functional_contract_mismatch":
            fault = "application_failure"
        if fault == "observed_transport_degradation":
            continue
        classes = {fault}
        classes.update(
            t.get("fault_class")
            for t in finding.get("terminal_trials", ())
            if t.get("status") == "OBSERVED_MISMATCH"
        )
        for cls in classes:
            if isinstance(cls, str):
                allowed.setdefault((service, cls), set()).update(
                    finding["supporting_evidence_ids"]
                )
    retained, unqualified = [], []
    for root in report.root_causes:
        key = root.get("service"), root.get("fault_class")
        if allowed.get(key, set()).intersection(
            root.get("supporting_evidence_ids", ())
        ):
            retained.append(root)
        else:
            unqualified.append(root)
    summary = {
        **report.evidence_summary,
        "observation_roster_scope": ROSTER_SCOPE,
        **(
            {
                "observation_roster_proof_mode": "prospectively_declared_enclosing_trace",
                "observation_roster_declared_proof_count": len(dependencies),
            }
            if dependencies
            else {}
        ),
        "observation_roster_status": "OBSERVED_SCOPE_FAULT"
        if findings
        else "OBSERVED_SCOPE_CLEAN"
        if complete
        else "OBSERVED_SCOPE_INCOMPLETE",
        "observation_roster_complete": complete,
        "observation_roster_assessment": cells,
        "observation_roster_findings": findings,
        "unqualified_ordinary_root_candidates": unqualified,
        "root_set_complete": False,
    }
    decision = report.decision
    reasons = set(report.abstention_reasons)
    if (
        decision == "NO_FAULT_CONFIRMED"
        or decision == "RECOMMEND_RECOVERY"
        and not retained
    ):
        decision = "ABSTAIN"
    if decision == "ABSTAIN":
        reasons.add("DECLARED_OBSERVATION_SCOPE_NOT_WHOLE_INCIDENT")
        if not complete:
            reasons.add("DECLARED_OBSERVATION_ROSTER_INCOMPLETE")
    return replace(
        report,
        decision=decision,
        evidence_summary=summary,
        abstention_reasons=tuple(sorted(reasons)),
        recommendations=(),
        root_causes=tuple(retained),
        multi_fault_detected=len(retained) >= 2,
    )


def _trace_needed(roster, required, records, now):
    """Use an acquired exact cell's parsed binding only to request evidence."""
    valid = classify_evidence_records(records, now).fresh_records
    ids = {id(row) for row in valid}
    trials = direct._current_trials(valid, records, now)
    for kind, cells in roster.items():
        for cell in cells:
            service, _, _, _, measurement = cell
            heads = _current_heads(kind, cell, records, ids, now)
            refs = {r.evidence_id for r in heads}
            if not refs or measurement[0] not in {
                "integer_operation",
                "sqlite_terminal",
            }:
                continue
            for (svc, _), (trial, support) in trials.items():
                if (
                    svc != service
                    or trial.enclosing is None
                    or not refs.intersection(support)
                ):
                    continue
                if (
                    measurement[0] == "sqlite_terminal"
                    and trial.execution.operation == measurement[1]
                ):
                    return True
                if measurement[0] == "integer_operation" and any(
                    spec[0] == service
                    and spec[1] == trial.execution.operation
                    and trial.contract_identity == (spec[2], spec[3])
                    for spec in required.get(kind, ())
                ):
                    return True
    return False


def _paid_dependency_potential(kind, cell, required, parsed, records, ids, now):
    """How many *observed* exact arithmetic obligations await an enclosing proof."""
    service = cell[0]
    refs = {row.evidence_id for row in _current_heads(kind, cell, records, ids, now)}
    specs = [spec for spec in required.get(kind, ()) if spec[0] == service]
    matches = [
        [
            t
            for _, t, _ in _matching_operation_trials(spec, service, parsed, refs)
            if t.enclosing is not None
        ]
        for spec in specs
    ]
    return bool(matches) and all(matches), sum(
        any(t.arithmetic_violation for t in group) for group in matches
    )


def _proof_aware_portfolio(
    roster,
    dependencies,
    required,
    available,
    tariffs,
    chosen,
    records,
    now,
    calls,
    budget,
):
    """Enumerate feasible action subsets, counting only potentially closed proofs.

    The objective is lexicographic: advance actual measured discrepancies,
    then possible complete declared cells and service coverage, then cheaper
    portfolios. No value is assigned to expected findings from unmeasured
    cells; predeclared source availability is only a planning possibility.
    """
    if calls <= 0 or budget <= 0:
        return ()
    paid = set(chosen)
    valid = classify_evidence_records(records, now).fresh_records
    ids = {id(row) for row in valid}
    parsed = direct._current_trials(valid, records, now)
    trace_paid = "distributed_traces" in paid
    paid_potential = {
        (kind, cell): _paid_dependency_potential(
            kind, cell, required, parsed, records, ids, now
        )
        for kind, cell in dependencies
        if kind in paid and not trace_paid
    }
    observed_trace_sources = (
        {
            trace: bool(_current_trace_refs(trace, records, ids, now))
            for trace in dependencies.values()
        }
        if trace_paid
        else {}
    )
    undeclared = {
        kind: tuple(cell for cell in cells if (kind, cell) not in dependencies)
        for kind, cells in roster.items()
    }
    incidental_trace = not trace_paid and _trace_needed(
        undeclared, required, records, now
    )
    actions = set(roster)
    if not trace_paid and (dependencies or incidental_trace):
        actions.add("distributed_traces")
    actions = sorted(actions.intersection(available) - paid)
    best = (0, 0, 0, 0, ())
    for width in range(1, min(calls, len(actions)) + 1):
        for subset in combinations(actions, width):
            cost = sum(tariffs[k] for k in subset)
            if cost > budget:
                continue
            projected = paid.union(subset)
            new_trace = "distributed_traces" in subset
            count = 0
            mismatches = 0
            services = set()
            for kind, cells in roster.items():
                for cell in cells:
                    trace_source = dependencies.get((kind, cell))
                    if trace_source is None:
                        if kind in subset:
                            count += 1
                            services.add(cell[0])
                        continue
                    if kind not in projected or "distributed_traces" not in projected:
                        continue
                    if trace_paid and not observed_trace_sources.get(
                        trace_source, False
                    ):
                        # A charged but wrong/missing source cannot complete
                        # a proof, and the source will never be reread.
                        continue
                    if kind in paid:
                        if not new_trace:
                            continue
                        can_close, actual_mismatches = paid_potential[(kind, cell)]
                        mismatches += actual_mismatches
                        if not can_close:
                            continue
                    count += 1
                    services.add(cell[0])
            # Existing acquired implicit bindings can still benefit from a
            # trace even when not listed prospectively by the caller.
            if incidental_trace and new_trace:
                count += 1
            key = (mismatches, count, len(services), -cost, subset)
            best = max(best, key)
    return best[-1]


def _collect_proof_aware_roster(
    roster,
    dependencies,
    required,
    available,
    tariffs,
    chosen,
    records,
    now,
    limit,
    budget,
    read,
    fatal_reasons,
):
    report = None
    while len(chosen) < limit:
        if report is not None and fatal_reasons.intersection(report.abstention_reasons):
            break
        remaining = budget - sum(tariffs[k] for k in chosen)
        portfolio = _proof_aware_portfolio(
            roster,
            dependencies,
            required,
            available,
            tariffs,
            chosen,
            records,
            now,
            limit - len(chosen),
            remaining,
        )
        if not portfolio:
            break
        primary = [k for k in portfolio if k != "distributed_traces"]
        valid = classify_evidence_records(records, now).fresh_records
        ids = {id(row) for row in valid}
        parsed = direct._current_trials(valid, records, now)
        # Prioritize a paid discrepancy awaiting actual enclosing proof.
        # Otherwise inspect the primary receipt before spending its proof cost.
        has_pending_mismatch = any(
            _paid_dependency_potential(kind, cell, required, parsed, records, ids, now)[
                1
            ]
            for kind, cell in dependencies
            if kind in chosen
        )
        if "distributed_traces" in portfolio and (not primary or has_pending_mismatch):
            kind = "distributed_traces"
        else:
            kind = max(
                primary,
                key=lambda k: (
                    any(kind == k for kind, _ in dependencies)
                    and "distributed_traces" in portfolio,
                    len(roster[k]) / tariffs[k],
                    -tariffs[k],
                    k,
                ),
            )
        result = read(kind, "declared_proof_aware_portfolio")
        if result is None:
            break
        report = result
    return report


def collect_roster(
    roster,
    required,
    available,
    tariffs,
    chosen,
    records,
    now,
    limit,
    budget,
    read,
    fatal_reasons,
    proof_dependencies=None,
):
    """Exact feasible static portfolios of declared measurement cells.

    Replan only after paid reads. A discovered enclosing proof obligation
    takes precedence over another speculative modality, if affordable.
    """
    if proof_dependencies:
        return _collect_proof_aware_roster(
            roster,
            proof_dependencies,
            required,
            available,
            tariffs,
            chosen,
            records,
            now,
            limit,
            budget,
            read,
            fatal_reasons,
        )
    report = None
    trace_requested = False

    def remaining():
        return budget - sum(tariffs[k] for k in chosen)

    while len(chosen) < limit and remaining() > 0:
        if report is not None and fatal_reasons.intersection(report.abstention_reasons):
            break
        if (
            not trace_requested
            and "distributed_traces" in available
            and _trace_needed(roster, required, records, now)
        ):
            trace_requested = True
            result = read("distributed_traces", "declared_observation_enclosing_trace")
            if result is not None:
                report = result
                continue
        options = sorted(set(roster).intersection(available) - set(chosen))
        choices = []
        for width in range(1, min(limit - len(chosen), len(options)) + 1):
            for subset in combinations(options, width):
                cost = sum(tariffs[k] for k in subset)
                if cost <= remaining():
                    cells = [cell for kind in subset for cell in roster[kind]]
                    choices.append(
                        (len(cells), len({cell[0] for cell in cells}), -cost, subset)
                    )
        if not choices:
            break
        _, _, _, portfolio = max(choices)
        # Get potential multi-stage operation proofs early when their needed
        # enclosing trace could still fit. Otherwise pursue the most declared
        # cells per unit; no assumptions about unseen result contents.
        chosen_kind = max(
            portfolio,
            key=lambda k: (
                k in {"timeseries_metrics", "runtime_diagnostics"}
                and "distributed_traces" in available
                and not trace_requested
                and limit - len(chosen) >= 2
                and tariffs[k] + tariffs["distributed_traces"] <= remaining(),
                len(roster[k]) / tariffs[k],
                -tariffs[k],
                k == "timeseries_metrics",
                k,
            ),
        )
        result = read(chosen_kind, "declared_observation_roster_cell")
        if result is None:
            break
        report = result
    return report
