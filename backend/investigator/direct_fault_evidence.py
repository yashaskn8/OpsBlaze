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
from typing import Any

from backend.integer_contracts import (
    is_int64 as _integer,
    replay_integer_contract as replay_integer_contract,
)
from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt
from backend.investigator.local_measurements import (
    TypedLocalMeasurement as TypedLocalMeasurement,
    classify_pinned_local_measurement as classify_pinned_local_measurement,
)
from backend.investigator.partial_findings import _Execution, _Functional, _execution_payload, _functional_payload
from backend.native_database_terminal import postgres_terminal_mechanism


# Primary and documented extended SQLite busy/locked result codes. These
# identify an engine concurrency conflict, not the lock holder or an exclusive
# incident initiator. https://www.sqlite.org/rescode.html
_SQLITE_CONCURRENCY_CODES=frozenset({5,6,261,262,517,773})
# SQLITE_FULL identifies a storage admission boundary. It may be a configured
# page quota rather than a filled physical disk; do not infer either cause.
_SQLITE_CAPACITY_CODES=frozenset({13})


def _sqlite_terminal_failure_code(raw: Mapping[str,Any], execution: _Execution) -> int | None:
    code=raw.get("sqlite_errorcode")
    if (type(code) is int and code in _SQLITE_CONCURRENCY_CODES | _SQLITE_CAPACITY_CODES
            and raw.get("database_engine")=="sqlite" and execution.outcome=="EXCEPTION"
            and execution.exception=="OperationalError" and raw.get("sqlstate") is None
            and not execution.child_failed):
        return code
    return None


def _postgres_terminal_failure(raw: Mapping[str,Any], execution: _Execution) -> tuple[str,str] | None:
    # An actual native engine terminal code is required. An enclosing
    # dependency rejection, other generic error, or contradictory engine
    # identity cannot become a local transaction mechanism.
    state=raw.get("sqlstate")
    if (raw.get("database_engine")!="postgres" or execution.outcome!="EXCEPTION"
            or execution.child_failed or raw.get("sqlite_errorcode") is not None):
        return None
    mechanism=postgres_terminal_mechanism(state,execution.exception)
    return (state,mechanism) if mechanism is not None else None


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
    sqlite_terminal_failure_code: int | None
    postgres_terminal_failure: tuple[str,str] | None
    postgres_returned: bool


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
                                           _sqlite_terminal_failure_code(raw_execution,exe),
                                           _postgres_terminal_failure(raw_execution,exe),
                                           raw_execution.get("database_engine")=="postgres"
                                           and exe.outcome=="RETURNED" and not exe.child_failed
                                           and raw_execution.get("sqlstate") is None
                                           and raw_execution.get("sqlite_errorcode") is None)].update(refs)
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
    require_arithmetic: bool = True,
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
        if require_arithmetic and not trial.arithmetic_checked:
            continue
        if not require_arithmetic and (trial.execution.outcome != "RETURNED" or trial.execution.child_failed):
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


def verified_terminal_return_trials(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[tuple[str,str],tuple[_Trial,set[str]]]:
    """Current returned invocations, not semantic output or no-fault conclusions.

    The caller must still independently require an actual terminal engine,
    operation and exact source revision. This deliberately uses the same
    trace consistency and enclosing proof gate as arithmetic verification.
    """
    trials = _current_trials(valid, original, now)
    traces,_ = _complete_traces(valid, request_origins) if request_origins is not None else ({},{})
    return _verify_trial_bindings(
        trials, valid, now=now, request_origins=request_origins,
        trace_sites=_trace_sites(traces), require_arithmetic=False,
    )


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


def _unresolved_pg_attempt(service,tid,trial,refs,reason="MIXED_OPERATION_ATTEMPTS_WITHOUT_BOUND_FINAL_OUTCOME"):
    return {"service":service,"trial_id":tid,"operation":trial.execution.operation,
            "sqlstate":trial.postgres_terminal_failure[0],
            "scope":"observed_local_attempt_terminal_outcome_unresolved",
            "reason":reason,
            "supporting_evidence_ids":sorted(refs)}


def _verified_pg_retry_lineage(trials,traces,trace_refs,sites,seen_results):
    """Actually observed final successful attempt in the same native logical call."""
    recovered={}
    for (caller,parent_id),(parent_trial,parent_refs) in trials.items():
        parent_sites=sites.get((caller,parent_id),[])
        if len(parent_sites)!=1:
            continue
        parent,trace=parent_sites[0]
        if (not _agrees(parent_trial.execution,parent,trace)
                or seen_results.get((caller,parent_id)) != {(parent["trace_id"],parent["outcome"])}):
            continue
        for gid,callee,attempts in parent_trial.execution.groups:
            if len(attempts)<2 or attempts[-1][1]!="RETURNED":
                continue
            final_id=attempts[-1][0]
            final=trials.get((callee,final_id))
            final_site=trace.get(final_id)
            if (final is None or not final[0].postgres_returned or final_site is None
                    or len(sites.get((callee,final_id),[]))!=1
                    or final_site["parent_span_id"]!=parent_id
                    or not _agrees(final[0].execution,final_site,trace)
                    or seen_results.get((callee,final_id)) != {(parent["trace_id"],"success")}
                    or any(sid in parent["failed_dependency_span_ids"] for sid,_ in attempts)):
                continue
            # Same logical call, same actual local engine/operation, distinct
            # observed attempt and actual later successful child return.
            for failed_id,outcome in attempts[:-1]:
                failed=trials.get((callee,failed_id))
                failed_site=trace.get(failed_id)
                if (outcome!="FAILED" or failed is None or failed[0].postgres_terminal_failure is None
                        or failed[0].execution.operation!=final[0].execution.operation
                        or failed_site is None or len(sites.get((callee,failed_id),[]))!=1
                        or failed_site["parent_span_id"]!=parent_id
                        or not _agrees(failed[0].execution,failed_site,trace)
                        or seen_results.get((callee,failed_id)) != {(parent["trace_id"],"local_exception")}
                        or failed_site["ended_ns"]>final_site["started_ns"]):
                    continue
                recovery={"service":callee,"trial_id":failed_id,"caller":caller,
                          "operation":failed[0].execution.operation,"returned_trial_id":final_id,
                          "parent_trial_id":parent_id,"call_id":gid,"trace_id":parent["trace_id"],
                          "attempt_ids":[sid for sid,_ in attempts],
                          "scope":"observed_same_native_call_returned_after_failed_attempt",
                          "supporting_evidence_ids":sorted(parent_refs | failed[1] | final[1] | trace_refs[parent["trace_id"]])}
                key=(callee,failed_id)
                if key not in recovered:
                    recovered[key]=recovery
    return recovered


def assess_native_database_attempts(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,Any]:
    """Separate observed native terminal failures, recovered attempts and unresolved attempts."""


    trials=_current_trials(valid,original,now)
    seen_results,_=_observed_trace_results(valid,now)
    traces, trace_refs=(_complete_traces(valid,request_origins) if request_origins is not None else ({},{}))
    sites=_trace_sites(traces)
    recovered={(callee,sid) for (trial,_refs) in trials.values()
               for _,callee,attempts in trial.execution.groups if attempts[-1][1]=="RETURNED"
               for sid,outcome in attempts[:-1] if outcome=="FAILED"}
    # Aggregate instrumentation may record several attempts of the same
    # local operation. A returned database attempt in that same actual
    # receipt creates unresolved terminal-vs-attempt scope, not evidence
    # that a particular failed attempt recovered. Distinct independent
    # receipts/operations are deliberately not such a relation.
    returned_aggregate_refs: dict[tuple[str,str],set[str]]=defaultdict(set)
    for (svc,_),(trial,refs) in trials.items():
        if trial.postgres_returned:
            returned_aggregate_refs[(svc,trial.execution.operation)].update(refs)
    resolved_retries = _verified_pg_retry_lineage(trials,traces,trace_refs,sites,seen_results)
    unresolved: list[dict[str,Any]]=[]
    confirmed: dict[str,list[dict[str,Any]]]=defaultdict(list)
    for (service,tid),(trial,refs) in sorted(trials.items()):
        code=trial.sqlite_terminal_failure_code
        postgres=trial.postgres_terminal_failure
        if code is None and postgres is None:
            continue
        mixed_refs = refs.intersection(returned_aggregate_refs[(service,trial.execution.operation)]) if postgres else set()
        if (service,tid) in recovered:
            if postgres is not None and (service,tid) not in resolved_retries:
                unresolved.append(_unresolved_pg_attempt(
                    service,tid,trial,refs,"CLAIMED_RETRY_WITHOUT_BOUND_FINAL_OUTCOME",
                ))
            continue
        # A standalone trial ID is service-local. A same-text span belonging
        # to another service is neither a witness nor a contradiction of this
        # measured native operation; never borrow that other service's refs.
        observations=seen_results.get((service,tid),set())
        containing=sites.get((service,tid),[])
        if (len(observations)>1 or any(outcome!="local_exception" for _,outcome in observations)
                or len(containing)>1 or any(not _agrees(trial.execution,site,trace) for site,trace in containing)):
            continue
        if mixed_refs:
            # Only explicitly observed final failed lineage proves which
            # mixed attempt remained a failed operation. Do not invent an
            # eventual result from a different returned trial or inspect an
            # unacquired parent receipt to decide.
            if len(containing)!=1:
                unresolved.append(_unresolved_pg_attempt(service,tid,trial,refs))
                continue
            site,trace=containing[0]
            lineage=_failed_request_lineage(site,trace,trials)
            if lineage is None:
                unresolved.append(_unresolved_pg_attempt(service,tid,trial,refs))
                continue
            refs=refs | lineage
        for site,_trace in containing:
            refs=refs | trace_refs[site["trace_id"]]
        if postgres is not None:
            sqlstate,mechanism=postgres
            native={"fault_class":"database_contention","mechanism":mechanism,"sqlstate":sqlstate}
        else:
            capacity = code in _SQLITE_CAPACITY_CODES
            native={"fault_class":"resource_pressure" if capacity else "database_contention",
                    "mechanism":"observed_sqlite_capacity_result" if capacity else "observed_sqlite_concurrency_result",
                    "sqlite_errorcode":code}
        confirmed[service].append({
            "service":service,"trial_id":tid,**native,
            "scope":"observed_local_database_operation",
            "supporting_evidence_ids":sorted(refs),
        })
    return {"confirmed":dict(confirmed),"unresolved":unresolved,
            "recovered":[v for _,v in sorted(resolved_retries.items())]}




def typed_native_database_failures(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,list[dict[str,Any]]]:
    return assess_native_database_attempts(valid,original,now=now,request_origins=request_origins)["confirmed"]


def typed_sqlite_failures(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,list[dict[str,Any]]]:
    """Existing SQLite-only projection of the shared native measurement gate."""
    rows=typed_native_database_failures(valid,original,now=now,request_origins=request_origins)
    return {svc: filtered for svc,events in rows.items()
            if (filtered:=[event for event in events if "sqlite_errorcode" in event])}


def typed_postgresql_failures(
    valid: Sequence[Receipt], original: Sequence[Receipt], *,
    now: datetime, request_origins: Mapping[str,Any] | None,
) -> dict[str,list[dict[str,Any]]]:
    """PostgreSQL-only projection; no transaction or recovery authority."""
    rows=typed_native_database_failures(valid,original,now=now,request_origins=request_origins)
    return {svc: filtered for svc,events in rows.items()
            if (filtered:=[event for event in events if "sqlstate" in event])}
