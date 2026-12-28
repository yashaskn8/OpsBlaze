"""Reproducible, exposed-development-only exact restore and resource experiment."""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
from statistics import median
import time
import tracemalloc

from backend.evaluation.genesis2_forecast_checkpoint import (
    MAX_CHECKPOINT_BYTES, dump_checkpoint, load_checkpoint,
)
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw


def experiment(data):
    series=data["series"]
    if len(series)!=data["dev_end"]:
        raise ValueError("checkpoint experiment expects DEV-only chronology")
    period,lower=data["period"],data["lower"]
    stops=tuple(s for s in (0,1,24,96,360,500,1000,2172,3240,4000,len(series)) if 0<=s<=len(series))
    stops=tuple(sorted(set(stops)))
    cutpoints=set(stops)

    def new():
        return StandaloneOnlineRaw(period=period,freeze_at=data["dev_end"],lower=lower)
    def restore(blob,n):
        return load_checkpoint(blob,expected_next_slot=n,period=period,lower=lower)
    original,other=new(),restore(dump_checkpoint(new()),0)
    samples=[]
    digest=hashlib.sha256()
    horizons=0
    stored={}
    for i,y in enumerate(series,1):
        expected=original.update(y)
        actual=other.update(y)
        if expected!=actual:
            raise AssertionError("checkpoint continuation changed a forecast")
        horizons+=len(actual)
        digest.update(json.dumps(actual,allow_nan=False,sort_keys=True).encode())
        if i in cutpoints:
            blob=dump_checkpoint(other)
            if blob!=dump_checkpoint(original):
                raise AssertionError("checkpoint changed exact state")
            stored[i]=blob
            other=restore(blob,i)
            if dump_checkpoint(other)!=blob:
                raise AssertionError("noncanonical restore")
            samples.append({"next_slot":i,"bytes":len(blob),
                            "sha256":hashlib.sha256(blob).hexdigest()})
    # Verify independent as-of prefix processing reproduces the saved bytes
    # without consulting subsequent input; mutable resumed copies do not alias.
    pivot=min(2172,len(series))
    frozen_blob=stored[pivot]
    independent=new()
    for v in series[:pivot]:
        independent.update(v)
    assert dump_checkpoint(independent)==frozen_blob
    resumed,untouched=restore(frozen_blob,pivot),restore(frozen_blob,pivot)
    divergent=series[pivot:pivot+12]
    for v in divergent:
        resumed.update(v)
    assert dump_checkpoint(untouched)==frozen_blob

    def run(restart):
        model=new()
        for i,y in enumerate(series,1):
            model.update(y)
            if restart and i in cutpoints:
                model=restore(dump_checkpoint(model),i)
        return model

    timings={"uninterrupted":[],"checkpoint_restore":[]}
    for restart in (False,True):
        run(restart)
    for j in range(5):
        order=(False,True) if j%2==0 else (True,False)
        for restart in order:
            gc.collect()
            t=time.process_time_ns()
            state=run(restart)
            timings["checkpoint_restore" if restart else "uninterrupted"].append((time.process_time_ns()-t)/1e9)
            del state

    def dumper():
        return dump_checkpoint(untouched)
    def loader():
        return restore(frozen_blob,pivot)
    codec={}
    for name,fn in (("encode",dumper),("decode",loader)):
        fn()
        elapsed=[]
        for _ in range(100):
            t=time.process_time_ns()
            result=fn()
            elapsed.append((time.process_time_ns()-t)/1e3)
            del result
        gc.collect()
        tracemalloc.start()
        result=fn()
        current,peak=tracemalloc.get_traced_memory()
        tracemalloc.stop()
        del result
        codec[name]={"process_cpu_us_samples":elapsed,"median_us":median(elapsed),
                     "peak_traced_bytes":peak,"retained_traced_bytes":current}
    return {"scope":"Exact output and state continuity, not accuracy. Exposed DEV values only. No warm-start state from held or future data.",
            "calendar_slots":len(series),"prediction_horizons":horizons,
            "prediction_stream_sha256":digest.hexdigest(),"nonidentical_outputs":0,
            "prefix_reconstruction_equal":True,"restored_instance_isolation":True,
            "serialized_checkpoints":samples,"max_serialized_bytes":max(x["bytes"] for x in samples),
            "checkpoint_byte_ceiling":MAX_CHECKPOINT_BYTES,
            "source":"Canonical versioned numeric JSON, sorted residual rank reconstructed, original frozen forecast source unchanged.",
            "whole_stream_cpu_s":{"samples":timings,"medians":{k:median(v) for k,v in timings.items()},
                                  "restart_count":len(samples),"repeats":5},
            "codec_at_slot":pivot,"codec_payload_bytes":len(frozen_blob),"codec":codec,
            "limits":"No durable write, freshness authentication, cryptographic integrity, trusted stream binding or multi-host crash recovery. Caller must bind to correct tenant/source and clock. Traced allocation excludes immutable input/native allocation and RSS. Timings separate from trace."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    raw=args.input.read_bytes()
    result=experiment(json.loads(raw))
    result["input_sha256"]=hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")

if __name__=="__main__":
    main()
