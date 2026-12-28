"""Label-free DEV-only feature-availability and ambiguity investigation.

Independent scorer may join aliases to DEV answers privately. This output
contains observation support counts, not labels, causal conclusions, raw spans,
or training targets. It is forbidden on the existing CAL/HELD population.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import time
from collections import Counter,defaultdict
from pathlib import Path

import pyarrow.parquet as pq

from backend.evaluation.observed_spans import observe_spans,overlap_us
from scripts.genesis_causal_prepare import PHASES
from scripts.genesis2_trace_run import read_phase_traces
from scripts.genesis2_trace_sets import graph_context,reference_limits,request_evidence
from scripts.genesis2_reference_innovations import by_trace,calibrate,contrast_rates,observe_rates


def named_rows(path,*,level=False):
    columns=["service_name"]+(["level"] if level else [])
    table=pq.read_table(path,columns=columns,use_threads=False).to_pydict()
    found=Counter(s for s in table["service_name"] if s)
    errors=Counter()
    if level:
        for svc,status in zip(table["service_name"],table["level"]):
            if svc and isinstance(status,str) and status.strip().upper() in {"ERROR","FATAL","CRITICAL"}:
                errors[svc]+=1
    return found,errors


def span_counts(obs):
    spans=Counter()
    traces=defaultdict(set)
    known=Counter()
    errors=Counter()
    direct=Counter()
    callers=defaultdict(set)
    callees=defaultdict(set)
    for key,row in obs.spans.items():
        svc,pid,_,start,duration,status=row
        spans[svc]+=1
        traces[svc].add(key[0])
        if status is not None:
            known[svc]+=1
        if status is True:
            errors[svc]+=1
            if key not in obs.overlapping_failed_child:
                direct[svc]+=1
        pkey=(key[0],pid) if pid else None
        if pkey not in obs.spans:
            continue
        parent=obs.spans[pkey]
        a,b=overlap_us(parent,start,duration)
        if b>a and parent[0]!=svc:
            callers[svc].add(parent[0])
            callees[parent[0]].add(svc)
    return spans,traces,known,errors,direct,callers,callees


def jaccard(a,b):
    union=a|b
    return len(a&b)/len(union) if union and a and b else None


def cards_case(folder):
    if not (folder/"READY").is_file():
        raise ValueError("missing admitted observation folder")
    start=time.process_time()
    roster=set()
    raw=[]
    phase_counts=[]
    for phase in PHASES:
        counts={}
        for kind in ("metrics","metrics_sum","metrics_histogram","logs","traces"):
            path=folder/f"{phase}_{kind}.parquet"
            counts[kind]=named_rows(path,level=kind=="logs")
            roster.update(counts[kind][0])
        phase_counts.append(counts)
        rows,_=read_phase_traces(folder/f"{phase}_traces.parquet",phase)
        raw.append(observe_spans(rows))
    if not roster or len(roster)>500:
        raise ValueError("candidate roster outside DEV diagnostic budget")
    normal,incident=raw
    ng,ig=by_trace(normal),by_trace(incident)
    totals=[span_counts(x) for x in raw]

    # Rank-independent reference-local evidence availability on actual matched strata.
    own,_,ref_ids=calibrate(normal,ng)
    nrates,_=observe_rates(normal,ng,ref_ids,own)
    irates,iwitness=observe_rates(incident,ig,ig,own,retain_positive=True)
    matched,strong=contrast_rates(nrates,irates)
    local_sets={s:set().union(*(set(iwitness[r[0]]) for r in rs)) for s,rs in strong.items()}

    # Within-endpoint symptomatic and nonsymptomatic exposure equivalence, independent
    # of the root labels. Missing/noncomparable strata do not produce support.
    nr,nchildren,_=graph_context(normal)
    ir,ichildren,_=graph_context(incident)
    tlim,olim,_=reference_limits(normal,nr,nchildren)
    requests,unknown,_=request_evidence(incident,sorted(ir.values()),ichildren,tlim,olim,roster)
    endpoint_labels=defaultdict(set)
    for rec in requests:
        endpoint_labels[rec.endpoint].add(rec.abnormal)
    comparable={key for key,labels in endpoint_labels.items() if labels=={False,True}}
    epos=defaultdict(set)
    eneg=defaultdict(set)
    local=defaultdict(set)
    blocks=defaultdict(set)
    for i,rec in enumerate(requests):
        if rec.endpoint not in comparable:
            continue
        for s in rec.services:
            (epos if rec.abnormal else eneg)[s].add(i)
            if rec.abnormal:
                blocks[s].add((rec.endpoint,rec.block))
        if rec.abnormal:
            for s in rec.local:
                local[s].add(i)

    rows={}
    for svc in sorted(roster):
        row={}
        for phase,counts,spandata in zip(PHASES,phase_counts,totals):
            spans,traces,known,errors,direct,callers,callees=spandata
            row[phase]={
                "named_gauge_rows":counts["metrics"][0][svc],
                "named_sum_rows":counts["metrics_sum"][0][svc],
                "named_histogram_rows":counts["metrics_histogram"][0][svc],
                "named_log_rows":counts["logs"][0][svc],
                "explicit_error_level_log_rows":counts["logs"][1][svc],
                "observed_validated_spans":spans[svc],"observed_trace_count":len(traces[svc]),
                "known_span_status_count":known[svc],"explicit_span_error_count":errors[svc],
                "error_without_observed_failed_child_count":direct[svc],
                "overlapping_caller_degree":len(callers[svc]),
                "overlapping_callee_degree":len(callees[svc]),
            }
        qualified=strong.get(svc,[])
        row.update({
            "reference_matched_strata":len(matched.get(svc,[])),
            "reference_strong_strata":len(qualified),
            "reference_strong_known_error_strata":sum(r[0][-1]=="explicit_local_error" for r in qualified),
            "reference_strong_exclusive_time_strata":sum(r[0][-1]=="exclusive_time" for r in qualified),
            "reference_unique_witness_traces":len(local_sets.get(svc,set())),
            "request_comparable_positive_traces":len(epos[svc]),
            "request_comparable_negative_traces":len(eneg[svc]),
            "request_comparable_positive_blocks":len(blocks[svc]),
            "request_comparable_local_witness_traces":len(local[svc]),
        })
        rows[svc]=row

    pairs=[]
    for a,b in itertools.combinations(sorted(roster),2):
        ap,bp=epos[a],epos[b]
        an,bn=eneg[a],eneg[b]
        aw,bw=local_sets.get(a,set()),local_sets.get(b,set())
        pairs.append({"services":[a,b],"request_positive_jaccard":jaccard(ap,bp),
                      "request_negative_jaccard":jaccard(an,bn),
                      "same_nonempty_comparable_request_exposures":bool(ap or an) and ap==bp and an==bn,
                      "reference_local_witness_jaccard":jaccard(aw,bw),
                      "reference_local_unique_witness_counts":[len(aw-bw),len(bw-aw)]})
    return {"case_id":folder.name,"candidate_roster":sorted(roster),"service_cards":rows,"pairs":pairs,
            "matched_request_endpoints":len(comparable),"unclassifiable_request_roots":unknown,
            "observability_scope":"actual projected service/operation/span evidence; physical host identity absent",
            "cpu_s":time.process_time()-start,"effect_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.split.name not in {"dev","exposed_dev"}:
        raise ValueError("identifiability cards restricted to declared DEV/exposed DEV")
    n=0
    with args.output.open("x",encoding="utf-8") as out:
        for folder in sorted(args.split.iterdir()):
            if not folder.is_dir() or not (folder/"READY").is_file():
                continue
            rec=cards_case(folder)
            out.write(json.dumps(rec,allow_nan=False,sort_keys=True)+"\n")
            out.flush()
            n+=1
    print(json.dumps({"cases":n,"sha256":hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__=="__main__":
    main()
