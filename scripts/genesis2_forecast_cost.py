"""Repeatable single-clock resource comparison on admitted DEV-only data.

All stream updates process every slot. Stateless incumbents receive identical
observable prefixes (last up to 360 slots), at the common every-sixth origin
request schedule; no future values. CPU and traced allocations measured
separately, because tracing materially changes timings.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import statistics
import time
import tracemalloc

from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster,HORIZONS
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw
from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.security_forecasting import forecast_series


def benchmark(data, repeats=3, prefix_slots=None, stream_only=False):
    values=data["series"]
    if len(values)!=data["dev_end"]:
        raise ValueError("cost benchmark expects only declared development observations")
    if prefix_slots is not None:
        if not 24<=prefix_slots<=len(values):
            raise ValueError("invalid DEV prefix length")
        values=values[:prefix_slots]
    if not 3<=repeats<=7:
        raise ValueError("repeats must be bounded")
    period,lower,stride=data["period"],data["lower"],data["stride"]
    freeze=data["dev_end"]
    def stream(cls):
        model=cls(period=period,freeze_at=freeze,lower=lower)
        for y in values:
            last=model.update(y)
        return model,last
    def stateless(fn):
        last=None
        for n in range(stride,len(values)+1,stride):
            last=fn(values[max(0,n-360):n])
        return last
    funcs={
        "frozen_full_family":lambda:stream(AdaptiveForecaster),
        "standalone_online_raw":lambda:stream(StandaloneOnlineRaw),
        "default_stateless":lambda:stateless(lambda p:forecast_series(p,step_seconds=1,horizons=HORIZONS,lower_bound=lower)),
        "guarded_stateless":lambda:stateless(lambda p:forecast_guarded_direct(p,horizons=HORIZONS,period=period,lower=lower)),
    }
    if stream_only:
        funcs={k:v for k,v in funcs.items() if k in {"frozen_full_family","standalone_online_raw"}}
    names=list(funcs)
    costs={n:[] for n in names}
    # One untimed full DEV warm-up per implementation, no held data.
    for fn in funcs.values():
        fn()
    for run in range(repeats):
        for name in names[run%len(names):]+names[:run%len(names)]:
            gc.collect()
            t=time.process_time_ns();obj=funcs[name]();costs[name].append((time.process_time_ns()-t)/1e9)
            del obj
    # Separate traced allocations over the complete matched DEV schedule.
    # Immutable input is already allocated before tracing.
    peaks={}
    for name in names:
        gc.collect()
        tracemalloc.start()
        obj=funcs[name]()
        cur,peak=tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peaks[name]={"retained_bytes":cur,"peak_bytes":peak}
        del obj
    return {"observed_dev_slots":sum(v is not None for v in values),"calendar_slots":len(values),
            "common_requested_origins":len(values)//stride,"repeats":repeats,
            "costs":{n:{"cpu_s_samples":costs[n],"cpu_s_median":statistics.median(costs[n]),**peaks[n]} for n in names},
            "scope":"End-to-end identical DEV observation chronology and same every-sixth request schedule. Stream methods update every hour and compute predictions even between requests. Family computes every research arm; optimized method one arm. CPU timing independent of tracemalloc. Peak traced allocation excludes immutable input and native allocator/RSS; not single-call serving or production throughput."}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("data",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--repeats",type=int,default=3)
    p.add_argument("--prefix-slots",type=int)
    p.add_argument("--stream-only",action="store_true")
    args=p.parse_args()
    raw=args.data.read_bytes()
    result=benchmark(json.loads(raw),args.repeats,args.prefix_slots,args.stream_only)
    result["input_sha256"]=hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(result,indent=2)+"\n")

if __name__=="__main__":
    main()
