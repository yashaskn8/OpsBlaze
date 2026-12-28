"""Custody-operated third-domain frozen replay and standalone parity accounting.

Only past measurements are given to methods. Held rows preserve Genesis I format;
cold rows are separate because point-only forecasts before interval calibration
must not be mistaken for full interval answers.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster, HORIZONS, METHODS
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw
from backend.evaluation.direct_forecast_guard import forecast_guarded_direct
from backend.security_forecasting import forecast_series

BASE=("opsblaze_incumbent","opsblaze_guarded_direct")
ALL=METHODS+BASE+("seasonal_naive",)


def _append(rows, forecasts, origin,h):
    for method in ALL:
        p,lo,hi=forecasts.get(method,(None,None,None))
        rows.append({"method":method,"origin":origin,"horizon":h,
                     "estimate":p,"lower":lo,"upper":hi})


def replay(data):
    values=data["series"]
    period=data["period"]
    freeze=data["dev_end"]
    cal=data["calibration_end"]
    stride=data["stride"]
    lower=data["lower"]
    if not 168<=freeze<=cal<=len(values) or cal%stride or not 1<=stride<=24:
        raise ValueError("invalid chronological splits or origin grid")
    model=AdaptiveForecaster(period=period,freeze_at=freeze,lower=lower)
    single=StandaloneOnlineRaw(period=period,freeze_at=freeze,lower=lower)
    naive=StandaloneOnlineRaw(period=period,freeze_at=freeze,lower=lower,seasonal_naive=True)
    costs={"adaptive_family_cpu_s":0.0,"standalone_online_raw_cpu_s":0.0,
           "seasonal_naive_cpu_s":0.0,**{n:0.0 for n in BASE}}
    rows,cold_rows=[],[]
    held_calls,cold_calls=0,0
    held_point_without_interval={name:0 for name in ALL}
    parity=0
    for i,actual in enumerate(values):
        origin=i+1
        t=time.process_time();full=model.update(actual);costs["adaptive_family_cpu_s"]+=time.process_time()-t
        t=time.process_time();one=single.update(actual);costs["standalone_online_raw_cpu_s"]+=time.process_time()-t
        t=time.process_time();sn=naive.update(actual);costs["seasonal_naive_cpu_s"]+=time.process_time()-t
        expected={h:{"online_raw":m["online_raw"]} for h,m in full.items()}
        if expected!=one:
            raise AssertionError("standalone diverges from frozen outputs")
        parity+=1
        cold=origin<=168
        held=origin>=cal
        if origin%stride or origin>=len(values) or not (cold or held):
            continue
        if held:
            held_calls+=1
        else:
            cold_calls+=1
        past=values[max(0,origin-360):origin]
        t=time.process_time()
        ordinary=forecast_series(past,step_seconds=1,horizons=HORIZONS,lower_bound=lower)
        costs[BASE[0]]+=time.process_time()-t
        t=time.process_time()
        guard=forecast_guarded_direct(past,horizons=HORIZONS,period=period,lower=lower)
        costs[BASE[1]]+=time.process_time()-t
        destination=rows if held else cold_rows
        for h in HORIZONS:
            if origin+h-1>=len(values) or (cold and origin+h-1>=168):
                continue
            forecasts=dict(full.get(h,{}))
            forecasts.update(sn.get(h,{}))
            norm=ordinary["horizons"].get(f"{h}s",{})
            alt=guard.get(h,{})
            forecasts[BASE[0]]=tuple(norm.get(k) for k in ("estimate","lower_90","upper_90"))
            forecasts[BASE[1]]=tuple(alt.get(k) for k in ("estimate","lower","upper"))
            # Keep even a point-only estimate in the separate cold-start table.
            # In held data, a partial interval must be counted as no full answer.
            if held:
                for name,triple in forecasts.items():
                    held_point_without_interval[name]+=int(triple[0] is not None and None in triple[1:])
                forecasts={name:triple if all(v is not None for v in triple) else (None,None,None)
                           for name,triple in forecasts.items()}
            _append(destination,forecasts,origin,h)
    return {"rows":rows,"cold_rows":cold_rows,"costs":costs,
            "standalone_parity_slots":parity,"held_point_without_interval":held_point_without_interval,
            "protocol":{"origin":"exclusive","target":"origin+horizon-1","horizons":HORIZONS,
                        "stride":stride,"score_start":cal,"history_incumbents":360,
                        "dev_end":freeze,"calibration_end":cal,
                        "stream_updates":len(values),"held_origin_calls":held_calls,
                        "cold_origin_calls":cold_calls,
                        "cost_limits":"Stream costs include earlier historical updates; baselines run sampled held and cold origins. Exact DEV all-clock standalone A/B separately.",
                        "cold_start":"First 168 publisher hours, every sixth origin, separate answer support; no warmup exclusions before origin 6."}}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    args.output.write_text(json.dumps(replay(json.loads(args.input.read_text())),allow_nan=False,separators=(",",":"))+"\n")

if __name__=="__main__":
    main()
