"""Worker-2-operated chronological prediction runner; output has no held truth."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster, HORIZONS, METHODS
from backend.security_forecasting import forecast_series
from backend.evaluation.direct_forecast_guard import forecast_guarded_direct

BASE = ("opsblaze_incumbent", "opsblaze_guarded_direct")
ALL = METHODS + BASE

def replay(data):
    values = data["series"]
    period = data["period"]
    freeze = data["dev_end"]
    cal = data["calibration_end"]
    stride = data.get("stride", 6)
    score_start = data.get("score_start", 168)
    lower = data.get("lower", 0)
    if not 168 <= freeze <= cal <= len(values):
        raise ValueError("invalid chronological splits")
    if not 1 <= stride <= 24:
        raise ValueError("invalid matched sampling stride")
    model = AdaptiveForecaster(period=period, freeze_at=freeze, lower=lower)
    costs = {"adaptive_stream_cpu_s":0.0, **{name:0.0 for name in BASE}}
    rows = []
    for i, actual in enumerate(values):
        origin = i+1
        tick = time.process_time()
        out = model.update(actual)
        costs["adaptive_stream_cpu_s"] += time.process_time()-tick
        if origin < score_start or origin % stride or origin >= len(values):
            continue
        past = values[max(0,origin-360):origin]
        tick = time.process_time()
        ordinary = forecast_series(past, step_seconds=1, horizons=HORIZONS, lower_bound=lower)
        costs[BASE[0]] += time.process_time()-tick
        tick = time.process_time()
        guarded = forecast_guarded_direct(past,horizons=HORIZONS,period=period,lower=lower)
        costs[BASE[1]] += time.process_time()-tick
        for h in HORIZONS:
            if origin+h-1 >= len(values):
                continue
            forecasts = dict(out.get(h, {}))
            normal_h = ordinary["horizons"].get(f"{h}s", {})
            alt_h = guarded.get(h,{})
            forecasts[BASE[0]] = tuple(normal_h.get(key) for key in ("estimate","lower_90","upper_90"))
            forecasts[BASE[1]] = tuple(alt_h.get(key) for key in ("estimate","lower","upper"))
            for name in ALL:
                p, lo, hi = forecasts.get(name, (None,None,None))
                rows.append({"method":name,"origin":origin,"horizon":h,"estimate":p,"lower":lo,"upper":hi})
    return {"rows":rows,"costs":costs,"protocol":{"origin":"exclusive","target":"origin+horizon-1",
             "horizons":HORIZONS,"stride":stride,"score_start":score_start,"history_incumbents":360,"dev_end":freeze,"calibration_end":cal,
             "learning":"observed target values admitted only at maturity; frozen expert selected before dev_end; periodic daily expert refresh; bounded online expert weights"}}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("input",type=Path);parser.add_argument("output",type=Path)
    args=parser.parse_args()
    data=json.loads(args.input.read_text())
    out=replay(data)
    args.output.write_text(json.dumps(out,allow_nan=False,separators=(",",":"))+"\n")

if __name__ == "__main__":
    main()
