"""Read W2-admitted masked folders; compare immutable prior and trace-set arms."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter
from pathlib import Path

import pyarrow.parquet as pq

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.enriched_rca_features import extract_observed_trace_features
from scripts.genesis_causal_prepare import MAX_PHASE_SPANS, PHASES, phase_gauges, row_names
from scripts.genesis_causal_research import (
    competing_hypotheses, observations, score_series,
)
from scripts.genesis2_trace_sets import infer


def status_receipt(otel, http):
    otel_label = {"Ok": "OK", "Error": "ERROR"}.get(otel)
    if isinstance(http, str) and len(http) == 3 and http.isascii() and http.isdecimal():
        http = int(http)
    http_label = None
    if type(http) is int and 200 <= http <= 299:
        http_label = "OK"
    elif type(http) is int and 500 <= http <= 599:
        http_label = "ERROR"
    if otel_label and http_label and otel_label != http_label:
        return None, True
    return otel_label or http_label, False


def read_phase_traces(path, phase):
    columns = ["service_name","trace_id","span_id","parent_span_id","operation_id",
               "duration","time_ns","attr.status_code"]
    schema = pq.ParquetFile(path).schema_arrow.names
    http_col = "attr.http.response.status_code"
    extra = [http_col] if http_col in schema else []
    table = pq.read_table(path, columns=columns+extra, use_threads=False).to_pydict()
    count = Counter(tid for tid in table["trace_id"] if tid)
    chosen = set()
    remaining = MAX_PHASE_SPANS
    for tid, n in sorted(count.items()):
        if n <= remaining:
            chosen.add(tid)
            remaining -= n
    data = []
    conflict = 0
    nrows = len(table["trace_id"])
    http_values = table.get(http_col, [None] * nrows)
    for svc, tid, sid, pid, operation, duration, ts, otel, http in zip(
            *(table[k] for k in columns), http_values):
        if not svc or tid not in chosen or not sid or duration is None or ts is None:
            continue
        label, incompatible = status_receipt(otel,http)
        conflict += int(incompatible)
        data.append((phase+":"+tid,sid,pid or None,svc,operation or "",ts/1e9,duration/1e3,label))
    return data, {"source_rows":nrows,"submitted":len(data),"status_conflicts":conflict}


def run_case(folder):
    start=time.process_time()
    if not (folder/"READY").is_file():
        raise ValueError("unready admitted observation case")
    roster=set()
    phase_series=[]
    n_bins=[]
    rows=[]
    trace_receipts={}
    for phase in PHASES:
        values,n=phase_gauges(folder/f"{phase}_metrics.parquet")
        phase_series.append(values)
        n_bins.append(n)
        for kind in ("metrics","metrics_sum","metrics_histogram","logs","traces"):
            roster |= row_names(folder/f"{phase}_{kind}.parquet")
        trace_rows, trace_receipt = read_phase_traces(folder/f"{phase}_traces.parquet",phase)
        rows.append(trace_rows)
        trace_receipts[phase]=trace_receipt
    candidates=sorted(roster)
    if not candidates:
        raise ValueError("no independently observed candidate roster")
    series={}
    for col in sorted(phase_series[0].keys() | phase_series[1].keys()):
        series[col]=[v.get(col,[None]*n) for v,n in zip(phase_series,n_bins)]
    dense={key: tuple([v for v in arr if v is not None] for arr in pair) for key,pair in series.items()}
    ingest_cpu=time.process_time()-start
    normal,incident=rows
    # Existing gauge-only comparator; a single root is its declared selected set,
    # not a claim that the original v4 returned an exact multi-root model.
    tick=time.process_time()
    v4=rank_causal_case(candidates=candidates,series_by_column=dense,config=CausalEngineConfig.omega_xi_v4())
    v4_call={"ranking":v4["ranking"],"abstain":v4["abstain"],"confidence":v4["confidence"],
             "roots":[] if v4["abstain"] else v4["ranking"][:1],
             "cpu_s":time.process_time()-tick}

    # Prior declared Genesis I competing hypothesis comparator uses actual
    # normal trace topology. New trace-target statuses don't change pre-call links.
    tick=time.process_time()
    offset=1+max((r[5] for r in normal),default=0.0)
    shifted=[(*r[:5],r[5]+offset,*r[6:]) for r in incident]
    trace=extract_observed_trace_features(normal+shifted,inject_time=offset,candidate_services=roster)
    edges=[(e["caller"],e["callee"]) for e in trace["edges_v2"] if e["pre_calls"]>0]
    trace_summary_cpu=time.process_time()-tick
    tick=time.process_time()
    columns,families=observations(candidates,series)
    raw_scores,onsets,_,_=score_series(candidates,columns,families,[])
    conditional,_,_,fits=score_series(candidates,columns,families,edges,conditional=bool(edges))
    old=competing_hypotheses(conditional,raw_scores,onsets,edges)
    old["cpu_s"]=time.process_time()-tick
    tick=time.process_time()
    trace_native=rank_causal_case(candidates=candidates,series_by_column=dense,trace_v2=trace)
    trace_call={"ranking":trace_native["ranking"],"abstain":trace_native["abstain"],
                "confidence":trace_native["confidence"],
                "roots":[] if trace_native["abstain"] else trace_native["ranking"][:1],
                "cpu_s":time.process_time()-tick}

    result=infer(normal,incident,candidates)
    diag=result.pop("diagnostic")
    # Shared extract/select CPU is not a per-method standalone time.
    for arm in result.values():
        arm["cpu_s"]=None
    result.update({"opsblaze_v4":v4_call,"genesis1_competing":old,
                   "opsblaze_default_metrics_traces":trace_call})
    return {"case_id":folder.name,"candidate_roster":candidates,"methods":result,
            "trace_receipts":trace_receipts,"gauge_columns":len(series),"observed_normal_edges":len(edges),
            "genesis1_conditional_fits":len(fits),
            "raw_ingest_cpu_s":ingest_cpu,"native_trace_summary_cpu_s":trace_summary_cpu,
            "trace_set_diagnostic":diag,"total_cpu_s":time.process_time()-start,
            "effect_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    total=0
    with args.output.open("x",encoding="utf-8") as out:
        for folder in sorted(args.split.iterdir()):
            if not folder.is_dir() or not (folder/"READY").is_file():
                continue
            rec=run_case(folder)
            out.write(json.dumps(rec,allow_nan=False,sort_keys=True)+"\n")
            out.flush()
            total+=1
            print(json.dumps({"case_id":folder.name,"cpu_s":rec["total_cpu_s"],
                              "observed_candidates":len(rec["candidate_roster"]),
                              "incident_classified":rec["trace_set_diagnostic"]["incident_classified"]}),
                  flush=True)
    print(json.dumps({"cases":total,"prediction_sha256":hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__=="__main__":
    main()
