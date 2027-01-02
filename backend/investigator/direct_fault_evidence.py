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
from math import prod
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
class _Trial:
    sample: _Functional | None
    execution: _Execution
    arithmetic_violation: bool
    contract_identity: tuple[str, tuple[int, ...]] | None
    elapsed: int | None
    limit: int | None
    version: str | None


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
    for svc, record, refs in _current_streams(valid, original, now):
        samples = _functional_payload(record.payload)
        executions = None if samples is None else _execution_payload(record.payload, samples)
        if executions is None or samples is None:
            continue
        raw_samples = {row["trial_id"]: row for row in record.payload["functional_observations"]}
        for tid, exe in executions.items():
            sample, raw = samples.get(tid), raw_samples.get(tid, {})
            contract = raw.get("equality_contract")
            expected = replay_integer_contract(contract)
            comparable = (_integer(raw.get("expected")) and _integer(raw.get("actual"))
                          and expected is not None and expected == raw["expected"])
            # A replayable conditional operation must have its realized operands,
            # returned result and terminal execution bound to the same trial.
            violation = (comparable and raw["actual"] != expected and exe.outcome == "RETURNED"
                         and not exe.child_failed)
            identity = (contract["operator"], tuple(contract["operands"])) if expected is not None else None
            elapsed, limit = raw.get("elapsed_ns"), raw.get("limit_ns")
            if not _integer(elapsed) or not _integer(limit) or elapsed < 0 or limit <= 0:
                elapsed, limit = None,None
            alternatives[(svc,tid)][_Trial(sample,exe,violation,identity,elapsed,limit,record.target_version)].update(refs)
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
        if len(options) != 1:
            continue
        item, refs = next(iter(options.items()))
        if any(len(groups[gid]) != 1 or any(len(spans[sid]) != 1 for sid,_ in attempts)
               for gid,_,attempts in item.execution.groups):
            continue
        trials[key]=(item,refs)
    return trials


def _complete_traces(admitted: Sequence[Receipt], origins: Mapping[str, Any]):
    """Use only captures already structurally qualified by the trace detector."""
    gaps = {row["trace_id"] for row in origins["unresolved_requests"]}
    rejected = set(origins["rejected_evidence_ids"])
    traces: dict[str, dict[str, dict[str, Any]]] = {}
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
    return traces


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
    traces = _complete_traces(valid,request_origins) if request_origins is not None else {}
    trace_sites: dict[tuple[str,str], list[tuple[Mapping[str,Any],Mapping[str,Any]]]] = defaultdict(list)
    for trace in traces.values():
        for tid,site in trace.items():
            trace_sites[(site["service"],tid)].append((site,trace))
    # A trace with missing siblings is not proof of a full path. An explicit
    # contradictory result on the same observed trial must still veto that
    # trial rather than disappear solely because the overall trace is incomplete.
    trace_results: dict[tuple[str,str],set[tuple[str,str]]] = defaultdict(set)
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
    for (svc,tid),(trial,refs) in sorted(trials.items()):
        sites=trace_sites.get((svc,tid),[])
        reported = trace_results.get((svc,tid),set())
        if (len(sites)>1 or len(reported)>1 or any(outcome != "success" for _,outcome in reported)
                or any(not _agrees(trial.execution,site,trace) for site,trace in sites)):
            continue
        if trial.arithmetic_violation:
            confirmed[svc].append({"service":svc,"trial_id":tid,
                                   "mechanism":"observed_conditional_operation_mismatch",
                                   "scope":"observed_operation_given_realized_inputs",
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
