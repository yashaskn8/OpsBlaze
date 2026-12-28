"""Run distinct reference-local research comparator without rerunning old arms."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from scripts.genesis_causal_prepare import PHASES,row_names
from scripts.genesis2_trace_run import read_phase_traces
from scripts.genesis2_reference_innovations import infer_reference_sets


def run_case(folder):
    started=time.process_time()
    if not (folder/"READY").is_file():
        raise ValueError("unready observation case")
    roster=set()
    rows=[]
    receipts={}
    for phase in PHASES:
        for kind in ("metrics","metrics_sum","metrics_histogram","traces","logs"):
            roster |= row_names(folder/f"{phase}_{kind}.parquet")
        data,receipt=read_phase_traces(folder/f"{phase}_traces.parquet",phase)
        rows.append(data)
        receipts[phase]=receipt
    candidates=sorted(roster)
    if not candidates:
        raise ValueError("empty observed candidate roster")
    ingest=time.process_time()-started
    result=infer_reference_sets(*rows,candidates)
    diag=result.pop("diagnostic")
    return {"case_id":folder.name,"candidate_roster":candidates,"methods":result,
            "trace_receipts":receipts,"reference_diagnostic":diag,
            "raw_ingest_cpu_s":ingest,"total_cpu_s":time.process_time()-started,
            "effect_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    n=0
    with args.output.open("x",encoding="utf-8") as out:
        for case in sorted(args.split.iterdir()):
            if not case.is_dir() or not (case/"READY").is_file():
                continue
            rec=run_case(case)
            out.write(json.dumps(rec,sort_keys=True,allow_nan=False)+"\n")
            out.flush()
            n+=1
            print(json.dumps({"case_id":rec["case_id"],"cpu_s":rec["total_cpu_s"],
                              "matched_strata":rec["reference_diagnostic"]["matched_strata"],
                              "strong_services":rec["reference_diagnostic"]["strong_services"]}),
                  flush=True)
    print(json.dumps({"cases":n,"prediction_sha256":hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__=="__main__":
    main()
