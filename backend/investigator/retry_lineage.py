"""Withhold generic current attribution from proven recovered native attempts."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime
import math
from typing import Any

from backend.investigator.direct_fault_evidence import _current_streams, _current_trials
from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt


def recovered_postgresql_log_scopes(
    valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime,
    recovered: Sequence[dict[str,Any]],
    unresolved: Sequence[dict[str,Any]] = (),
) -> dict[str,dict[str,Any]]:
    """Require coherent complete rosters and exact same-window aggregate logs.

    Matching counts are not an event identity. The actual request lineage
    must already have been cross-checked, and all local terminal failures
    in the observed roster must be either verified recovered or explicitly
    unresolved mixed attempts. Generic logs then cannot independently prove
    a terminal local cause. Unresolved is not recovery; raw receipts and
    independently measured other mechanisms remain available.
    """
    if not recovered and not unresolved:
        return {}
    proof_by_service: dict[str,dict[str,dict[str,Any]]]=defaultdict(dict)
    for proof in [*recovered,*unresolved]:
        proof_by_service[proof["service"]][proof["trial_id"]]=proof
    unresolved_keys={(p["service"],p["trial_id"]) for p in unresolved}
    trials=_current_trials(valid,original,now)
    streams: dict[str,list[tuple[Receipt,set[str]]]]=defaultdict(list)
    source_keys: dict[str,set[tuple[str,str]]]=defaultdict(set)
    for rec in original:
        if (isinstance(rec,Receipt) and isinstance(rec.target_service,str)
                and isinstance(rec.source_kind,str) and isinstance(rec.source_id,str)
                and isinstance(rec.payload,dict) and "execution_observations" in rec.payload):
            source_keys[rec.target_service].add((rec.source_kind,rec.source_id))
    for svc,row,refs in _current_streams(valid,original,now):
        if "execution_observations" in row.payload:
            streams[svc].append((row,refs))
    receipt_times: dict[str,set[datetime]]=defaultdict(set)
    for rec in valid:
        receipt_times[rec.evidence_id].add(rec.observed_at)
    result={}
    for svc,proofs in sorted(proof_by_service.items()):
        heads=streams.get(svc,[])
        if not heads or { (row.source_kind,row.source_id) for row,_ in heads }!=source_keys[svc]:
            continue
        first=heads[0][0]
        clock=first.observed_at
        if any(row.observed_at!=clock or row.target_version!=first.target_version for row,_ in heads):
            continue
        rosters=[]
        for row,_ in heads:
            raw=row.payload["execution_observations"]
            if not isinstance(raw,list) or not raw:
                break
            ids={e["trial_id"] for e in raw if isinstance(e,dict) and isinstance(e.get("trial_id"),str)}
            if len(ids)!=len(raw) or len(ids)!=row.payload.get("attempted_sample_count"):
                break
            rosters.append(ids)
        if len(rosters)!=len(heads) or any(ids!=rosters[0] for ids in rosters):
            continue
        local={tid:trials[(svc,tid)][0] for tid in rosters[0] if (svc,tid) in trials}
        if set(local)!=rosters[0] or any(
            t.arithmetic_violation or t.sample is not None and not t.sample.matches
            or t.execution.outcome=="EXCEPTION" and t.postgres_terminal_failure is None
            or t.execution.outcome=="RETURNED" and not t.postgres_returned
            or t.execution.outcome not in {"RETURNED","EXCEPTION"} for t in local.values()
        ):
            continue
        failed={tid for tid,t in local.items() if t.postgres_terminal_failure is not None}
        if not failed or not failed<=proofs.keys():
            continue
        proof_refs={ref for tid in failed for ref in proofs[tid]["supporting_evidence_ids"]}
        if any(receipt_times.get(ref) != {clock} for ref in proof_refs):
            continue
        categories=Counter(local[tid].execution.exception.lower() for tid in failed)
        log_refs=set()
        valid_logs=True
        for log in valid:
            if (log.source_kind!="application_logs" or log.target_service!=svc
                    or log.observed_at!=clock or log.target_version!=first.target_version):
                # A different explicit service revision may represent separate
                # work even at the same wall clock. Keep its independent logs.
                continue
            p=log.payload
            cats,count,total,ratio=(p.get(k) for k in ("error_categories","error_count","total_lines","error_ratio"))
            if (p.get("truncated") is True or type(count) is not int or count!=len(failed)
                    or type(total) is not int or total!=len(local)
                    or not isinstance(cats,dict) or any(not isinstance(k,str) or type(v) is not int or v<=0 for k,v in cats.items())
                    or len({k.lower() for k in cats})!=len(cats)
                    or Counter({k.lower():v for k,v in cats.items()})!=categories
                    or type(ratio) not in (int,float) or not 0<=ratio<=1 or not math.isfinite(ratio)
                    or abs(ratio-count/total)>0.000050001):
                valid_logs=False
                break
            log_refs.add(log.evidence_id)
        if not valid_logs or not log_refs:
            continue
        # Conditionally withhold compact trace corroboration only for captured
        # callers whose actual failed attempts are all known recovered, and
        # only for compatible same-window bounded aggregate counts.
        groups: dict[tuple[str,str,str],set[str]]={}
        caller_failed: Counter[str]=Counter()
        ambiguous = any((svc,tid) in unresolved_keys for tid in failed)
        for tid in failed:
            p=proofs[tid]
            if (svc,tid) in unresolved_keys:
                continue
            groups[(p["caller"],p["trace_id"],p["call_id"])]=set(p["attempt_ids"])
            caller_failed[p["caller"]]+=1
        caller_attempts: Counter[str]=Counter()
        for (caller,_,_),attempts in groups.items():
            caller_attempts[caller]+=len(attempts)
        result[svc]={"service":svc,"observed_at":clock.isoformat(),"target_version":first.target_version,
                     "recovered_trial_ids":sorted(tid for tid in failed if (svc,tid) not in unresolved_keys),
                     "unresolved_trial_ids":sorted(tid for tid in failed if (svc,tid) in unresolved_keys),
                     "log_evidence_ids":sorted(log_refs),
                     "caller_attempt_bounds":{c:{"errors":n,"calls":caller_attempts[c]} for c,n in sorted(caller_failed.items())},
                     "unresolved_attempt_bounds":{"errors":len(failed),"calls":len(local)} if ambiguous else None,
                     "supporting_evidence_ids":sorted(proof_refs | log_refs),
                     "scope":("unresolved_native_attempt_logs_not_terminal_local_cause" if ambiguous
                              else "observed_recovered_attempt_logs_not_current_terminal_local_cause")}
    return result
