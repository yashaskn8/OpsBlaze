"""Research-only path explanation conditioned on unchanged native v4 decisions."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import defaultdict,deque
from pathlib import Path

from backend.evaluation.causal_rca_engine import CausalEngineConfig,rank_causal_case
from backend.evaluation.observed_spans import observe_spans,overlap_us
from scripts.genesis2_reference_innovations import by_trace,calibrate,contrast_rates,observe_rates,path_receipts


# The declared frozen Genesis I path comparator settings. The archive entry
# verifies parity against its implementation; pure path controls do not import
# optional Numpy or PyArrow merely to access the two constants.
LEGACY_THRESHOLD=3.5
LEGACY_HOPS=3


def connected_edges(roots,edges):
    """Only nodes reachable from exact predicted roots in supported edge union."""
    adjacency=defaultdict(set)
    for a,b in edges:
        adjacency[a].add(b)
    reached=set(roots)
    queue=deque(roots)
    chosen=set()
    while queue:
        a=queue.popleft()
        for b in adjacency[a]:
            chosen.add((a,b))
            if b not in reached:
                reached.add(b)
                queue.append(b)
    return sorted(chosen)


def same_root_output(v4,edges,*,cpu_s,details=None):
    """No path evidence can alter a native root decision, even on abstention."""
    roots=list(v4["roots"])
    if v4["abstain"] and roots:
        raise ValueError("invalid incumbent root abstention contract")
    keep=connected_edges(roots,edges) if not v4["abstain"] else []
    return {"ranking":list(v4["ranking"]),"roots":roots,"abstain":v4["abstain"],
            "confidence":v4["confidence"],"plausible_edges":keep,
            "plausible_nodes":sorted({n for e in keep for n in e}),
            "path_abstain":not keep,"cpu_s":cpu_s,
            "rejected_disconnected_edges":len(set(map(tuple,edges))-set(keep)),
            "path_details":details or {}}


def normal_overlap_edges(obs):
    edges=set()
    for key,child in obs.spans.items():
        svc,pid,_,start,duration,_=child
        parent_key=(key[0],pid) if pid else None
        if parent_key not in obs.spans:
            continue
        parent=obs.spans[parent_key]
        a,b=overlap_us(parent,start,duration)
        if b>a and svc!=parent[0]:
            edges.add((parent[0],svc))  # observed call direction
    return sorted(edges)


def legacy_root_paths(roots,scores,onsets,edges):
    """Genesis I temporal/onset path logic with fixed v4 roots, no root rerank."""
    affected={s for s in scores if scores[s]>=LEGACY_THRESHOLD and s in onsets}
    reverse=defaultdict(list)
    for caller,callee in sorted(edges):
        if caller in affected and callee in affected and onsets[callee]<=onsets[caller]+1:
            reverse[callee].append(caller)
    paths=set()
    for origin in roots:
        if origin not in affected:
            continue
        visited={origin}
        queue=deque([(origin,0)])
        while queue:
            node,depth=queue.popleft()
            if depth>=LEGACY_HOPS:
                continue
            for caller in reverse[node]:
                if caller not in visited:
                    visited.add(caller)
                    paths.add((node,caller))
                    queue.append((caller,depth+1))
    return sorted(paths)


def reference_paths(roots,normal,incident):
    if not roots:
        return [],{"matched_root_count":0,"strong_root_count":0,"raw_two_trace_witness_support":0,
                   "stops":{}}
    ng,ig=by_trace(normal),by_trace(incident)
    own,total,ref_ids=calibrate(normal,ng)
    nrates,_=observe_rates(normal,ng,ref_ids,own)
    irates,witness=observe_rates(incident,ig,ig,own,retain_positive=True)
    matched,strong=contrast_rates(nrates,irates)
    strong_keys={row[0] for root in roots for row in strong.get(root,())}
    edges,stopped,support=path_receipts(incident,strong_keys,witness,total,roots)
    return edges,{"matched_root_count":sum(root in matched for root in roots),
                  "strong_root_count":sum(root in strong for root in roots),
                  "strong_root_strata":len(strong_keys),
                  "raw_two_trace_witness_support":support,"stops":stopped}


def prep(folder):
    from scripts.genesis2_trace_run import read_phase_traces
    from scripts.genesis_causal_prepare import PHASES,phase_gauges,row_names

    if not (folder/"READY").is_file():
        raise ValueError("unready W2 observation folder")
    roster=set()
    phases=[]
    bins=[]
    spans=[]
    receipts={}
    for phase in PHASES:
        values,n=phase_gauges(folder/f"{phase}_metrics.parquet")
        phases.append(values)
        bins.append(n)
        for kind in ("metrics","metrics_sum","metrics_histogram","traces","logs"):
            roster |= row_names(folder/f"{phase}_{kind}.parquet")
        data,receipt=read_phase_traces(folder/f"{phase}_traces.parquet",phase)
        spans.append(data)
        receipts[phase]=receipt
    candidates=sorted(roster)
    if not candidates:
        raise ValueError("missing observed roster")
    series={col:[v.get(col,[None]*n) for v,n in zip(phases,bins)]
            for col in sorted(phases[0].keys()|phases[1].keys())}
    return candidates,series,spans,receipts


def run_case(folder,prior):
    from scripts.genesis_causal_research import THRESHOLD,THREE_HOPS,observations,score_series

    if (LEGACY_THRESHOLD,LEGACY_HOPS)!=(THRESHOLD,THREE_HOPS):
        raise ValueError("legacy path constants differ from frozen comparator")
    start=time.process_time()
    candidates,series,spans,receipts=prep(folder)
    ingest_cpu=time.process_time()-start
    rank_start=time.process_time()
    if prior is not None:
        if prior["candidate_roster"]!=candidates:
            raise ValueError("incumbent DEV roster mismatch")
        v4=prior["methods"]["opsblaze_v4"]
        expected_roots=[] if v4["abstain"] else v4["ranking"][:1]
        if v4["roots"]!=expected_roots:
            raise ValueError("incumbent DEV root decision mismatch")
        root_cpu=0.0  # reuse, not a speedup claim
    else:
        dense={key:tuple([v for v in arr if v is not None] for arr in pair) for key,pair in series.items()}
        out=rank_causal_case(candidates=candidates,series_by_column=dense,config=CausalEngineConfig.omega_xi_v4())
        v4={"ranking":out["ranking"],"abstain":out["abstain"],"confidence":out["confidence"],
            "roots":[] if out["abstain"] else out["ranking"][:1]}
        root_cpu=time.process_time()-rank_start
    if set(v4["ranking"])!=set(candidates) or len(v4["ranking"])!=len(candidates):
        raise ValueError("invalid incumbent rank roster")
    roots=v4["roots"]
    parse_start=time.process_time()
    normal,incident=[observe_spans(rows) for rows in spans]
    parse_cpu=time.process_time()-parse_start
    tick=time.process_time()
    if roots:
        columns,families=observations(candidates,series)
        scores,onsets,_,_=score_series(candidates,columns,families,[])
        legacy=legacy_root_paths(roots,scores,onsets,normal_overlap_edges(normal))
    else:
        legacy=[]
    legacy_cpu=time.process_time()-tick
    tick=time.process_time()
    refined,details=reference_paths(roots,normal,incident)
    ref_cpu=time.process_time()-tick
    result={
        "v4_no_path":same_root_output(v4,[],cpu_s=0.0),
        "v4_legacy_path":same_root_output(v4,legacy,cpu_s=legacy_cpu),
        "v4_reference_path":same_root_output(v4,refined,cpu_s=ref_cpu,details=details),
    }
    return {"case_id":folder.name,"candidate_roster":candidates,"methods":result,
            "trace_receipts":receipts,"root_rank_reused":prior is not None,
            "root_rank_cpu_s":root_cpu,"raw_ingest_cpu_s":ingest_cpu,
            "shared_span_validation_cpu_s":parse_cpu,"total_cpu_s":time.process_time()-start,
            "effect_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--prior-v4",type=Path)
    args=parser.parse_args()
    prior=None
    if args.prior_v4:
        if args.split.name not in {"dev","exposed_dev"}:
            raise ValueError("reuse prior predictions only on declared development cases")
        prior={row["case_id"]:row for row in map(json.loads,args.prior_v4.read_text().splitlines())}
    seen=set()
    with args.output.open("x",encoding="utf-8") as out:
        for path in sorted(args.split.iterdir()):
            if not path.is_dir() or not (path/"READY").is_file():
                continue
            result=run_case(path,prior[path.name] if prior is not None else None)
            out.write(json.dumps(result,sort_keys=True,allow_nan=False)+"\n")
            out.flush()
            seen.add(path.name)
            print(json.dumps({"case_id":path.name,"cpu_s":result["total_cpu_s"],
                              "root_answered":not result["methods"]["v4_no_path"]["abstain"],
                              "ref_path_edges":len(result["methods"]["v4_reference_path"]["plausible_edges"])}),
                  flush=True)
    if prior is not None and seen!=set(prior):
        raise ValueError("incomplete matched DEV replay")
    print(json.dumps({"cases":len(seen),"prediction_sha256":hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__=="__main__":
    main()
