"""Custody-run frozen full point/interval comparators plus phase-conditioned arms."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import time

from backend.evaluation.genesis_adaptive_forecast import HORIZONS
from backend.evaluation.genesis2_phase_interval import PhaseIntervalForecaster,NEW_ARMS
from scripts.genesis2_forecast_replay import replay


def all_forecasts(data):
    result=replay(data)
    model=PhaseIntervalForecaster(period=data["period"],freeze_at=data["dev_end"],lower=data["lower"])
    existing={}
    for key in ("rows","cold_rows"):
        existing[key]={ (r["origin"],r["horizon"],r["method"]):r for r in result[key]}
    values=data["series"]
    seconds=0.
    compared=0
    partial={name:0 for name in NEW_ARMS}
    for i,y in enumerate(values):
        origin=i+1
        tick=time.process_time();output=model.update(y);seconds+=time.process_time()-tick
        cold=origin<=168
        held=origin>=data["calibration_end"]
        if origin%data["stride"] or origin>=len(values) or not(cold or held):
            continue
        key="rows" if held else "cold_rows"
        for h in HORIZONS:
            if origin+h-1>=len(values) or (cold and origin+h-1>=168):
                continue
            rows=output.get(h,{})
            for original,new in (("online_raw","online_raw"),("online","phase_normalized")):
                m=existing[key][(origin,h,original)]
                triple=rows.get(new,(None,None,None))
                if held and None in triple:
                    triple=(None,None,None)
                if tuple(m[k] for k in ("estimate","lower","upper"))!=triple:
                    raise AssertionError("phase research changed original point/raw or normalized forecast")
                compared+=1
            for name in NEW_ARMS:
                p,lo,hi=rows.get(name,(None,None,None))
                if held and None in (p,lo,hi):
                    partial[name]+=int(p is not None)
                    p=lo=hi=None
                result[key].append({"method":name,"origin":origin,"horizon":h,
                                    "estimate":p,"lower":lo,"upper":hi})
    result["costs"]["phase_all_arms_cpu_s"]=seconds
    result["held_point_without_interval"].update(partial)
    result["phase_original_parity_rows"]=compared
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    args.output.write_text(json.dumps(all_forecasts(json.loads(args.input.read_text())),allow_nan=False,separators=(",",":"))+"\n")

if __name__=="__main__":
    main()
