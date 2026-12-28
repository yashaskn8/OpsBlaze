"""Extract typed producer evidence from steward-projected chronological windows."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path

import pyarrow.parquet as pq

from backend.evaluation.typed_operational_cards import (
    MeasuredSample,
    canonical,
    extract_cards,
)
from scripts.project_genesis_operational_windows import project as old_project

WINDOW_NS = 60_000_000_000


def _digest(fields):
    return hashlib.sha256(canonical(fields)).hexdigest()


def measured_rows(d):
    for modality in ("metrics","logs","traces"):
        p = d/(modality+".parquet")
        if not p.is_file():
            continue
        for batch in pq.ParquetFile(p).iter_batches(batch_size=4096,use_threads=False):
            for r in batch.to_pylist():
                service, ts = r.get("service_name"), r.get("time_ns")
                if not service or type(ts) is not int or not 0 <= ts < WINDOW_NS:
                    continue
                if modality == "metrics":
                    k = r.get("metric"); x = r.get("value")
                    if not k or x is None or type(x) not in (float,int) or not -1e100<=x<=1e100:
                        continue
                    yield MeasuredSample(modality,service,k,"publisher_native:"+k,ts,_digest([d.name,service,ts,k,x]),x)
                elif modality == "logs":
                    l = str(r.get("level") or "").upper()
                    # Unknown level is not an observed non-error.
                    if l not in ("ERROR","FATAL","CRITICAL","WARN","WARNING","INFO","INFORMATION","DEBUG","TRACE","NOTICE"):
                        continue
                    ref = _digest([d.name,service,ts,l,r.get("template_token")])
                    yield MeasuredSample(modality,service,"error_level_share","binary_level",ts,ref,float(l in ("ERROR","FATAL","CRITICAL")))
                    yield MeasuredSample(modality,service,"warn_level_share","binary_level",ts,ref,float(l in ("WARN","WARNING")))
                else:
                    if not r.get("trace_id") or not r.get("span_id"):
                        continue
                    ref = _digest([d.name,r["trace_id"],r["span_id"]])
                    duration = r.get("duration")
                    if duration is not None and 0<=duration<=1e100:
                        yield MeasuredSample(modality,service,"span_duration","publisher_native_duration",ts,ref,duration)
                    status = str(r.get("attr.status_code") or "").upper()
                    code = r.get("attr.http.response.status_code")
                    if status in ("ERROR","STATUS_CODE_ERROR") or (code is not None and 500<=code<=599):
                        state = 1.0
                    elif status in ("OK","STATUS_CODE_OK") or (code is not None and 200<=code<400):
                        state = 0.0
                    else:
                        continue
                    yield MeasuredSample(modality,service,"explicit_span_error_share","binary_observed_status",ts,ref,state)


def project(d):
    start=time.process_time()
    cards,admission=extract_cards(measured_rows(d),window_ns=WINDOW_NS)
    old=old_project(d)
    return {"cards":[asdict(c) for c in cards],"admission":admission,
            "historical_pooled":old["families"],"records":old["records"],"tally":old["tally"],
            "elapsed_cpu":time.process_time()-start}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("source",type=Path)
    p.add_argument("destination",type=Path)
    a=p.parse_args()
    a.destination.mkdir(exist_ok=True,parents=True)
    for item in json.loads((a.source/"manifest.json").read_bytes()):
        wid=item["window_id"]; d=a.source/item["split"]/wid; dst=a.destination/(wid+".json")
        if not (d/"READY").is_file() or dst.exists():
            continue
        row=project(d)
        dst.write_text(json.dumps({**item,**row},sort_keys=True,allow_nan=False))
        print(wid,item["split"],len(row["cards"]),flush=True)


if __name__=="__main__":
    main()
