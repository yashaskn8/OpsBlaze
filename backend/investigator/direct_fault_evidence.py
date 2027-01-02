"""Replay bounded local-operation observations for the ordinary detector.

Arithmetic replay establishes a violation of the specified operation on the
observed operands, conditional on collector fidelity and a correct specification.
It does not establish an exhaustive incident root set. Exception paths and elapsed
budget violations are measured operational sites, not proof of initiating cause.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from math import isfinite, prod
from typing import Any

from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt
from backend.investigator.partial_findings import _Execution, _Functional, _execution_payload, _functional_payload


def _integer(x: Any) -> bool:
    return type(x) is int and -(2**63) <= x < 2**63


def replay_integer_contract(contract: object) -> int | None:
    """Small declarative integer algebra; malformed inputs never become evidence."""
    if not isinstance(contract, dict) or set(contract) != {"operator","operands"}:
        return None
    op, values = contract["operator"], contract["operands"]
    if not isinstance(values, list) or not 1 <= len(values) <= 16 or not all(_integer(x) for x in values):
        return None
    if op == "identity" and len(values) == 1:
        result = values[0]
    elif op == "sum":
        result = sum(values)
    elif op == "product":
        result = prod(values)
    elif op == "difference" and len(values) == 2:
        result = values[0] - values[1]
    else:
        return None
    return result if _integer(result) else None



@dataclass(frozen=True)
class TypedLocalMeasurement:
    """Scope-specific interpretation of a structured current collector point.

    None is reserved for historical shapes lacking the scoped measurement
    contract. UNSCOPED and INVALID are never local negative or positive proofs.
    """

    fault_class: str
    status: str
    scope: str
    strength: float = 0.0


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= 2**53-1


def _nonnegative(value: object) -> bool:
    if type(value) not in (int,float):
        return False
    try:
        return isfinite(value) and value >= 0
    except OverflowError:
        return False


def _postgres_measurement(p: Mapping[str,Any]) -> TypedLocalMeasurement | None:
    scope=p.get("stats_scope")
    if scope is None:
        return None
    def result(status, detail, strength=0.0):
        return TypedLocalMeasurement("database_contention",status,detail,strength)

    if scope not in ("shared_cluster","database_bound_plus_cluster_capacity"):
        return result("UNSCOPED","unknown_database_measurement_scope")
    waits, locks, delay, util, contended=(p.get(k) for k in (
        "lock_waiting_queries","ungranted_locks","max_lock_wait_seconds","connection_utilization","contended",
    ))
    if (p.get("reachable") is not True or not _count(waits) or not _count(locks)
            or not _nonnegative(delay) or not _nonnegative(util) or type(contended) is not bool
            or ((waits or locks) and not contended)
            or delay > 0 and not waits):
        return result("INVALID","inconsistent_database_lock_measurement")
    if scope == "database_bound_plus_cluster_capacity":
        database=p.get("database_name")
        own,active,cluster,maxconn,shared,cluster_util=(p.get(k) for k in (
            "total_connections","active_connections","cluster_connections","max_connections",
            "shared_ungranted_locks","cluster_connection_utilization",
        ))
        if (not isinstance(database,str) or not database or len(database)>128 or not database.isprintable()
                or not all(_count(v) for v in (own,active,cluster,maxconn,shared))
                or maxconn==0 or active>own or own>cluster or waits>own
                or not _nonnegative(cluster_util)
                or abs(util-round(own/maxconn,4))>1e-8
                or abs(cluster_util-round(cluster/maxconn,4))>1e-8
                or contended != bool(waits or locks or cluster_util>=.85)):
            return result("INVALID","inconsistent_database_and_cluster_counters")
    # The gateway's compact shared_cluster scope still carries genuine
    # database-specific local lock counts, but not a local connection quota.
    # Its overall contended flag includes cluster connection pressure.
    if waits or locks:
        return result("POSITIVE","database_bound_lock_acquisition",5.0+min(2.0,delay*.5))
    if contended:
        return result("UNSCOPED","shared_cluster_capacity_not_localized")
    return result("NEGATIVE","no_local_lock_wait_observed")


def _queue_measurement(p: Mapping[str,Any]) -> TypedLocalMeasurement | None:
    keys=("queue_capacity","enqueue_attempt_count","blocked_enqueue_count","failed_enqueue_count")
    if not any(k in p for k in keys):
        return None
    def result(status, detail, strength=0.0):
        return TypedLocalMeasurement("resource_pressure",status,detail,strength)

    capacity,total,blocked,failed=(p.get(k) for k in keys)
    depth,wait,sat=(p.get(k) for k in ("queue_depth","queue_wait_ms","saturated"))
    if (not all(_count(v) for v in (capacity,total,blocked,failed,depth))
            or capacity==0 or total==0 or not 0<=failed<=blocked<=total
            or depth>capacity or type(sat) is not bool or not _nonnegative(wait)
            or blocked>0 and (depth!=capacity or wait<=0)
            or depth==capacity and not sat):
        return result("INVALID","inconsistent_bounded_queue_counters")
    for key in ("cpu_utilization","memory_utilization","pool_utilization"):
        util=p.get(key)
        if util is not None and (not _nonnegative(util) or util>1):
            return result("INVALID","invalid_resource_utilization")
    if failed:
        # An actual terminal enqueue failed while the measured queue was at
        # capacity. This establishes local resource admission pressure, not
        # evidence that CPU, memory, another service or a user caused it.
        return result("POSITIVE","observed_failed_enqueue_at_queue_capacity",5.0)
    if sat or blocked:
        return result("UNSCOPED","saturation_or_recovered_wait_without_terminal_enqueue_failure")
    return result("NEGATIVE","observed_enqueue_without_local_admission_failure")


def classify_pinned_local_measurement(record: Receipt) -> TypedLocalMeasurement | None:
    """Replay scoped PostgreSQL/queue measurements without relabeling legacy shapes."""
    if record.source_kind=="postgresql_observation":
        return _postgres_measurement(record.payload)
    if record.source_kind=="resource_queue_metrics":
        return _queue_measurement(record.payload)
    return None


# Primary and documented extended SQLite busy/locked result codes. These
# identify an engine concurrency conflict, not the lock holder or an exclusive
# incident initiator. https://www.sqlite.org/rescode.html
_SQLITE_CONCURRENCY_CODES=frozenset({5,6,261,262,517,773})


def _sqlite_concurrency_code(raw: Mapping[str,Any], execution: _Execution) -> int | None:
    code=raw.get("sqlite_errorcode")
    if (type(code) is int and code in _SQLITE_CONCURRENCY_CODES
            and raw.get("database_engine")=="sqlite" and execution.outcome=="EXCEPTION"
            and execution.exception=="OperationalError" and not execution.child_failed):
        return code
    return None


@dataclass(frozen=True)
class _EnclosingSpan:
    """Actual inner event, on the same captured monotonic time coordinate as its wrapper."""

    trace_id: str
    span_id: str
    started_ns: int
    ended_ns: int


def _read_enclosing_span(value: object, trial_id: str) -> _EnclosingSpan | None:
    if not isinstance(value,dict) or set(value) != {"trace_id","span_id","started_ns","ended_ns"}:
        return None
    trace, span, start, stop = (value[k] for k in ("trace_id","span_id","started_ns","ended_ns"))
    if (not all(isinstance(v,str) and 0 < len(v) <= 128 and v.isprintable()
                and v == v.strip() and v != trial_id for v in (trace,span))
            or type(start) is not int or type(stop) is not int or not 0 <= start < stop < 2**63):
        return None
    return _EnclosingSpan(trace,span,start,stop)


@dataclass(frozen=True)
class _Trial:
    sample: _Functional | None
    execution: _Execution
    arithmetic_violation: bool
    arithmetic_checked: bool
    contract_identity: tuple[str, tuple[int, ...]] | None
    elapsed: int | None
    limit: int | None
    version: str | None
    enclosing: _EnclosingSpan | None
    sqlite_concurrency_code: int | None


def _current_streams(valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime):
    """Select admitted current instrument/registry heads; never fall back to stale probes."""
    admitted = {id(r) for r in valid}
    streams: dict[tuple[str, str, str],list[Receipt]] = defaultdict(list)
    blocked = set()
    for r in original:
        if (not isinstance(r,Receipt) or not isinstance(r.source_id,str) or not isinstance(r.target_service,str)
                or not (r.source_kind == "timeseries_metrics"
                        or r.source_kind == "runtime_diagnostics" and r.source_id == "ops.runtime")):
            continue
        key = (r.target_service,r.source_kind,r.source_id)
        if (not isinstance(r.observed_at,datetime) or r.observed_at.tzinfo is None
                or r.observed_at.utcoffset() is None):
            blocked.add(key)
            continue
        head=streams[key]
        if not head or r.observed_at > head[0].observed_at:
            head[:]=[r]
        elif r.observed_at == head[0].observed_at:
            head.append(r)
    for key,heads in sorted(streams.items()):
        if key in blocked or any(id(r) not in admitted or not r.observed_at <= r.ingested_at <= now for r in heads):
            continue
        if len({(r.sha256,r.target_version) for r in heads}) == 1:
            yield key[0],heads[0],{r.evidence_id for r in heads}


def _current_trials(valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime):
    alternatives: dict[tuple[str, str], dict[_Trial, set[str]]] = defaultdict(lambda: defaultdict(set))
    invalid_bindings: set[tuple[str,str]] = set()
    for svc, record, refs in _current_streams(valid, original, now):
        samples = _functional_payload(record.payload)
        executions = None if samples is None else _execution_payload(record.payload, samples)
        if executions is None or samples is None:
            continue
        raw_samples = {row["trial_id"]: row for row in record.payload["functional_observations"]}
        raw_executions = {row["trial_id"]: row for row in record.payload["execution_observations"]}
        for tid, exe in executions.items():
            sample, raw = samples.get(tid), raw_samples.get(tid, {})
            enclosing = None
            raw_execution = raw_executions[tid]
            if "enclosing_span" in raw or "enclosing_span" in raw_execution:
                enclosing = _read_enclosing_span(raw.get("enclosing_span"),tid)
                execution_enclosing = _read_enclosing_span(raw_execution.get("enclosing_span"),tid)
                # A separate inner observation must be captured at actual
                # execution, on both rows; never relabel a transport result.
                # It describes pure local arithmetic over realized operands,
                # not child attempts attributed to a different invocation.
                if (enclosing is None or enclosing != execution_enclosing
                        or exe.outcome != "RETURNED" or exe.groups):
                    invalid_bindings.add((svc,tid))
                    continue
            contract = raw.get("equality_contract")
            expected = replay_integer_contract(contract)
            comparable = (_integer(raw.get("expected")) and _integer(raw.get("actual"))
                          and expected is not None and expected == raw["expected"])
            # A replayable conditional operation must have its realized operands,
            # returned result and terminal execution bound to the same trial.
            checked = comparable and exe.outcome == "RETURNED" and not exe.child_failed
            violation = checked and raw["actual"] != expected
            identity = (contract["operator"], tuple(contract["operands"])) if expected is not None else None
            elapsed, limit = raw.get("elapsed_ns"), raw.get("limit_ns")
            if not _integer(elapsed) or not _integer(limit) or elapsed < 0 or limit <= 0:
                elapsed, limit = None,None
            alternatives[(svc,tid)][_Trial(sample,exe,violation,checked,identity,elapsed,limit,record.target_version,enclosing,
                                           _sqlite_concurrency_code(raw_execution,exe))].update(refs)
    # An attempt ID cannot represent multiple unrelated logical invocations.
    groups: dict[str,set[tuple[str,str]]] = defaultdict(set)
    spans: dict[str,set[tuple[str,str]]] = defaultdict(set)
    for key, options in alternatives.items():
        for item in options:
            for gid,_,attempts in item.execution.groups:
                groups[gid].add(key)
                for sid,_ in attempts:
                    spans[sid].add(key)
    trials = {}
    for key, options in alternatives.items():
        if key in invalid_bindings or len(options) != 1:
            continue
        item, refs = next(iter(options.items()))
        if any(len(groups[gid]) != 1 or any(len(spans[sid]) != 1 for sid,_ in attempts)
               for gid,_,attempts in item.execution.groups):
            continue
        trials[key]=(item,refs)
    return trials


def _complete_traces(admitted: Sequence[Receipt], origins: Mapping[str, Any], *,
                     allow_unexplained_outcome: bool = False):
    """Use only captures already structurally qualified by the trace detector.

    An unexplained terminal HTTP failure is not a gap in captured span identities
    or intervals. A separate measured inner operation can still be bound to it.
    The original failure-lineage and elapsed checks use the stricter default.
    """
    gaps = {row["trace_id"] for row in origins["unresolved_requests"]
            if not allow_unexplained_outcome or set(row["reasons"]) != {"UNEXPLAINED_FAILED_OPERATION"}}
    rejected = set(origins["rejected_evidence_ids"])
    traces: dict[str, dict[str, dict[str, Any]]] = {}
    receipts: dict[str,set[str]] = defaultdict(set)
    for rec in admitted:
        if rec.evidence_id in rejected or rec.source_kind != "distributed_traces":
            continue
        parsed = rec.payload.get("spans")
        if not isinstance(parsed,list) or not parsed or not isinstance(parsed[0],dict):
            continue
        trace = parsed[0].get("trace_id")
        if not isinstance(trace,str) or trace in gaps:
            continue
        # The verifier accepts a single complete trace per matching identity,
        # rejecting contradictory copies. Reuse that validated graph.
        if all(isinstance(row,dict) and isinstance(row.get("span_id"),str) for row in parsed):
            traces[trace]={row["span_id"]:row for row in parsed}
            receipts[trace].add(rec.evidence_id)
    return traces,receipts


def _agrees(exe: _Execution, here: Mapping[str, Any], trace: Mapping[str, Mapping[str, Any]]) -> bool:
    expected = {"RETURNED":"success","EXCEPTION":"local_exception","DEPENDENCY_FAILURE":"dependency_rejection"}
    if expected.get(exe.outcome) != here["outcome"]:
        return False
    observed = {sid:(svc,outcome) for _,svc,attempts in exe.groups for sid,outcome in attempts}
    if set(observed) != set(here["child_span_ids"]):
        return False
    for sid,(svc,outcome) in observed.items():
        other = trace.get(sid)
        if (other is None or other["service"] != svc
                or (other["status_code"] >= 400) != (outcome == "FAILED")):
            return False
    return True


def _failed_request_lineage(
    here: Mapping[str,Any], trace: Mapping[str, Mapping[str,Any]],
    trials: Mapping[tuple[str,str], tuple[_Trial,set[str]]],
) -> set[str] | None:
    """Every enclosing measured invocation must actually reject that final failed child."""
    refs: set[str] = set()
    child = here
    while child["parent_span_id"] is not None:
        parent = trace.get(child["parent_span_id"])
        if parent is None or parent["outcome"] != "dependency_rejection":
            return None
        test = trials.get((parent["service"],parent["span_id"]))
        if test is None or not _agrees(test[0].execution,parent,trace):
            return None
        if child["span_id"] not in parent["failed_dependency_span_ids"]:
            return None
        if not any(svc == child["service"] and attempts[-1] == (child["span_id"],"FAILED")
                   for _,svc,attempts in test[0].execution.groups):
            return None
        refs.update(test[1])
        child=parent
    return refs


def _trace_sites(traces):
    trace_sites: dict[tuple[str,str], list[tuple[Mapping[str,Any],Mapping[str,Any]]]] = defaultdict(list)
    for trace in traces.values():
        for tid,site in trace.items():
            trace_sites[(site["service"],tid)].append((site,trace))
    return trace_sites


def _observed_trace_results(valid: Sequence[Receipt], now: datetime):
    # A trace with missing siblings is not proof of a full path. An explicit
    # contradictory result on the same observed trial must still veto that
    # trial rather than disappear solely because the overall trace is incomplete.
    trace_results: dict[tuple[str,str],set[tuple[str,str]]] = defaultdict(set)
    actual_span_ids: set[str] = set()
    for rec in valid:
        raw = rec.payload.get("spans") if rec.source_kind == "distributed_traces" else None
        if (not isinstance(raw,list) or len(raw) > 64
                or rec.observed_at > now or rec.ingested_at > now):
            continue
        for site in raw:
            if not isinstance(site,dict):
                continue
            service, tid, trace_id, outcome = (site.get(k) for k in ("service","span_id","trace_id","outcome"))
            if (all(isinstance(x,str) for x in (service,tid,trace_id,outcome))
                    and outcome in ("success","local_exception","dependency_rejection","other_failure")):
                trace_results[(service,tid)].add((trace_id,outcome))
                actual_span_ids.add(tid)
    return trace_results,actual_span_ids


def _verify_trial_bindings(
    trials: Mapping[tuple[str,str], tuple[_Trial,set[str]]],
    valid: Sequence[Receipt], *, now: datetime, request_origins: Mapping[str,Any] | None,
    trace_sites: Mapping[tuple[str,str], list[tuple[Mapping[str,Any],Mapping[str,Any]]]],
) -> dict[tuple[str,str],tuple[_Trial,set[str]]]:
    """One shared proof gate for clean completion and detected mismatches."""
    verified = {}
    binding_traces, binding_receipts = (_complete_traces(valid,request_origins,allow_unexplained_outcome=True)
                                       if request_origins is not None else ({},{}))
    trace_results, actual_span_ids = _observed_trace_results(valid,now)
    inner_id_scopes: dict[str,set[str]] = defaultdict(set)
    for service,tid in trials:
        inner_id_scopes[tid].add(service)
    for (svc,tid),(trial,refs) in sorted(trials.items()):
        sites=trace_sites.get((svc,tid),[])
        reported = trace_results.get((svc,tid),set())
        if (len(sites)>1 or len(reported)>1 or any(outcome != "success" for _,outcome in reported)
                or any(not _agrees(trial.execution,site,trace) for site,trace in sites)):
            continue
        if not trial.arithmetic_checked:
            continue
        if trial.enclosing is not None:
            binding=trial.enclosing
            trace=binding_traces.get(binding.trace_id,{})
            wrapper=trace.get(binding.span_id)
            # The enclosed trial's outcome describes its own completed
            # arithmetic callback, not the HTTP wrapper. No exception to
            # normal same-span outcome consistency is made. A different
            # actual identity, same-source interval containment and an
            # admitted enclosing trace are necessary for this proof lane.
            if (tid in actual_span_ids or len(inner_id_scopes[tid]) != 1
                    or wrapper is None or wrapper["service"] != svc
                    or trace_results.get((svc,binding.span_id)) != {(binding.trace_id,wrapper["outcome"])}
                    or not wrapper["started_ns"] <= binding.started_ns < binding.ended_ns <= wrapper["ended_ns"]
                    or (wrapper["started_ns"],wrapper["ended_ns"]) == (binding.started_ns,binding.ended_ns)):
                continue
            refs=refs | binding_receipts[binding.trace_id]
        verified[(svc,tid)]=(trial,refs)
    return verified


def verified_current_trials(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[tuple[str,str],tuple[_Trial,set[str]]]:
    """Return exact clean/mismatch trials and every required admitted citation.

    Both outputs use the same arithmetic replay, current-stream, contradiction
    and enclosing-span rules. Callers must apply their separately declared
    operation and source scope before accepting a required observation.
    """
    trials = _current_trials(valid,original,now)
    traces,_ = _complete_traces(valid,request_origins) if request_origins is not None else ({},{})
    return _verify_trial_bindings(trials,valid,now=now,request_origins=request_origins,
                                  trace_sites=_trace_sites(traces))


def direct_failure_witnesses(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,Any]:
    """Return confirmed arithmetic violations and non-causal measured-site evidence.

    The admission and trace verification arguments are internal engine outputs,
    not supplied certifications. No root-set or recovery authority follows.
    """
    trials = _current_trials(valid,original,now)
    confirmed: dict[str,list[dict[str,Any]]] = defaultdict(list)
    unresolved: list[dict[str,Any]] = []
    traces, _ = _complete_traces(valid,request_origins) if request_origins is not None else ({},{})
    trace_sites = _trace_sites(traces)
    verified = _verify_trial_bindings(trials,valid,now=now,request_origins=request_origins,
                                      trace_sites=trace_sites)
    for (svc,tid),(trial,refs) in verified.items():
        if trial.arithmetic_violation:
            binding = trial.enclosing
            binding_fields=({"enclosing_trace_id":binding.trace_id,"enclosing_span_id":binding.span_id,
                             "observation_scope":"distinct_measured_inner_operation_not_transport_outcome"}
                            if binding is not None else {})
            confirmed[svc].append({"service":svc,"trial_id":tid,
                                   "mechanism":"observed_conditional_operation_mismatch",
                                   "scope":"observed_operation_given_realized_inputs", **binding_fields,
                                   "supporting_evidence_ids":sorted(refs)})
    if request_origins is not None:
        for event in request_origins["local_events"]:
            svc,tid,event_kind = (event[k] for k in ("service","span_id","mechanism"))
            observed = trials.get((svc,tid))
            trace=traces.get(event["trace_id"])
            site=trace.get(tid) if trace else None
            if (observed is None or trace is None or site is None
                    or len(trace_sites.get((svc,tid),[])) != 1
                    or not _agrees(observed[0].execution,site,trace)):
                continue
            trial, refs=observed
            evidence=set(event["supporting_evidence_ids"]) | refs
            if event_kind == "observed_local_exception" and not trial.execution.child_failed:
                lineage=_failed_request_lineage(site,trace,trials)
                if lineage is None:
                    continue
                # Even with a real failed-request lineage, an incorrect input
                # may have provoked the exception. No valid-input proof exists.
                unresolved.append({"service":svc,"trial_id":tid,
                                   "mechanism":"observed_exception_with_failed_request_lineage",
                                   "scope":"observed_failed_request_operation",
                                   "reason":"INITIATING_CAUSE_NOT_ESTABLISHED",
                                   "supporting_evidence_ids":sorted(evidence | lineage)})
            elif (event_kind == "local_elapsed_budget_exceeded" and trial.elapsed is not None
                  and trial.limit is not None and trial.elapsed > trial.limit
                  and Fraction(str(event["local_budget_ms"])) * 1_000_000 == trial.limit):
                unresolved.append({"service":svc,"trial_id":tid,
                                   "mechanism":"observed_local_elapsed_bound_violation",
                                   "scope":"measured_nonchild_elapsed_bound",
                                   "reason":"TIMING_MECHANISM_AND_PARENT_CAUSAL_IMPACT_NOT_ESTABLISHED",
                                   "supporting_evidence_ids":sorted(evidence)})
    return {"confirmed":dict(confirmed),"unresolved":unresolved}


def typed_sqlite_failures(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,list[dict[str,Any]]]:
    """Direct local SQLite concurrency failures; do not promote recovered attempts."""
    trials=_current_trials(valid,original,now)
    seen_results,_=_observed_trace_results(valid,now)
    traces, trace_refs=(_complete_traces(valid,request_origins) if request_origins is not None else ({},{}))
    sites=_trace_sites(traces)
    recovered={(callee,sid) for (trial,_refs) in trials.values()
               for _,callee,attempts in trial.execution.groups if attempts[-1][1]=="RETURNED"
               for sid,outcome in attempts[:-1] if outcome=="FAILED"}
    confirmed: dict[str,list[dict[str,Any]]]=defaultdict(list)
    for (service,tid),(trial,refs) in sorted(trials.items()):
        code=trial.sqlite_concurrency_code
        if code is None or (service,tid) in recovered:
            continue
        observations=seen_results.get((service,tid),set())
        containing=sites.get((service,tid),[])
        if (len(observations)>1 or any(outcome!="local_exception" for _,outcome in observations)
                or len(containing)>1 or any(not _agrees(trial.execution,site,trace) for site,trace in containing)):
            continue
        for site,_trace in containing:
            refs=refs | trace_refs[site["trace_id"]]
        confirmed[service].append({
            "service":service,"trial_id":tid,"fault_class":"database_contention",
            "mechanism":"observed_sqlite_concurrency_result","scope":"observed_local_database_operation",
            "sqlite_errorcode":code,"supporting_evidence_ids":sorted(refs),
        })
    return dict(confirmed)
