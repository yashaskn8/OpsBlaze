"""DEV-only delayed-receipt stress on real measured values.

Arrival schedules are artificial, frozen independently of values. This is not
observed production arrival latency. Compare two methods with identical
late-delivered feature observations; only learning from late outcomes differs.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
from statistics import mean
import time

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw
from backend.evaluation.genesis_adaptive_forecast import HORIZONS

ONSET=360


def _delay(t,scenario):
    if t<ONSET:
        return 0
    if scenario=="constant3":
        return 3
    if scenario=="burst6":
        phase=(t-ONSET)%48
        return 18-phase if 12<=phase<18 else 0
    raise ValueError("unknown delay scenario")


def _metrics(rows,keys):
    errors=[]; widths=[];w90=[];covered=[]
    for key in keys:
        y,(p,lo,hi)=rows[key]
        errors.append(abs(y-p))
        widths.append(hi-lo);w90.append(hi-lo+20*max(0.,lo-y,y-hi))
        covered.append(lo<=y<=hi)
    if not keys:
        return {"n":0}
    return {"n":len(keys),"mae":mean(errors),"rmse":math.sqrt(mean(a*a for a in errors)),
            "winkler90":mean(w90),"width":mean(widths),"coverage90":mean(covered)}


def evaluate(data, scenario):
    values=data["series"]
    if len(values)!=data["dev_end"] or len(values)<=ONSET+168:
        raise ValueError("development-only sufficient chronology required")
    models={"learn_late":DelayedOnlineRaw(),"ignore_late_feedback":DelayedOnlineRaw(learn_late=False),
            "immediate_reference":StandaloneOnlineRaw(freeze_at=data["dev_end"])}
    arrivals=defaultdict(list)
    scored={name:{} for name in models}
    support={name:{"points":0,"intervals":0} for name in models}
    costs={name:0.0 for name in models}
    delayed=observed_targets=total_targets=0
    for i,y in enumerate(values):
        if y is not None:
            lag=_delay(i,scenario)
            arrivals[i+lag].append((i,y))
            delayed+=lag>0
        batch=arrivals.pop(i,[])
        origin=i+1
        reports={}
        for name,m in models.items():
            tick=time.process_time()
            result=m.update(y) if name=="immediate_reference" else m.step(batch)
            costs[name]+=time.process_time()-tick
            reports[name]=result
        if origin<=ONSET or origin%data["stride"]:
            continue
        for h in HORIZONS:
            target=origin+h-1
            if target>=len(values):
                continue
            total_targets+=1
            truth=values[target]
            if truth is None:
                continue
            observed_targets+=1
            for name,result in reports.items():
                prediction=result.get(h,{}).get("online_raw",(None,None,None))
                support[name]["points"]+=prediction[0] is not None
                if None not in prediction:
                    scored[name][(origin,h)]=(truth,prediction)
                    support[name]["intervals"]+=1
    common=sorted(set.intersection(*(set(s) for s in scored.values())))
    methods={}
    for name,rows in scored.items():
        methods[name]={"support":support[name],"matched":_metrics(rows,common),
                       "by_horizon":{str(h):_metrics(rows,[k for k in common if k[1]==h]) for h in HORIZONS}}
    return {"scenario":scenario,"delayed_observed_receipts":delayed,"total_target_slots":total_targets,
            "observed_targets":observed_targets,"matched_intervals":len(common),"methods":methods,"cpu_s":costs,
            "limits":"Artificial timing on real DEV values, not an independent held experiment or measured arrival latency. Immediate reference has privileged timing and is diagnostic only. No default adoption."}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    raw=args.input.read_bytes()
    data=json.loads(raw)
    result={"input_sha256":hashlib.sha256(raw).hexdigest(),"scenarios":[evaluate(data,s) for s in ("constant3","burst6")],
            "schedule_fixed_before_read":"360 warmup hours; then every receipt delayed exactly3h, or six-hour repeated batches every48h. All event-time outcomes retain observed truth, only inputs delayed. No held labels."}
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")

if __name__=="__main__":
    main()
