"""DEV-only phase interval selection; declared gate before fresh-domain holdout."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import mean
from backend.evaluation.genesis2_phase_interval import PhaseIntervalForecaster,ARMS
from backend.evaluation.genesis_adaptive_forecast import HORIZONS

ALL=ARMS+("interval_selector",)


def evaluate(data):
    values=data["series"]
    if len(values)!=data["dev_end"]:
        raise ValueError("expected only admitted development data")
    model=PhaseIntervalForecaster(period=data["period"],freeze_at=data["dev_end"],lower=data["lower"])
    # Predeclared latter half DEV, matched requests. All interval arms receive
    # exactly the same point forecast and chronologically matured targets.
    start=len(values)//2
    rows=defaultdict(dict)
    slots=observed=0
    for i,y in enumerate(values):
        predicted=model.update(y)
        origin=i+1
        if origin<start or origin%data["stride"]:
            continue
        for h in HORIZONS:
            target=origin+h-1
            if target>=len(values):
                continue
            slots+=1
            truth=values[target]
            if truth is None:
                continue
            observed+=1
            for arm in ALL:
                p,lo,hi=predicted.get(h,{}).get(arm,(None,None,None))
                if None not in (p,lo,hi):
                    rows[arm][(origin,h)]=(truth,p,lo,hi)
    common=sorted(set.intersection(*(set(rows[arm]) for arm in ALL)))
    def stats(arm,keys):
        triples=[rows[arm][k] for k in keys]
        return {"n":len(keys),"mae":mean(abs(y-p) for y,p,_,_ in triples),
                "width":mean(hi-lo for _,_,lo,hi in triples),
                "coverage90":mean(lo<=y<=hi for y,_,lo,hi in triples),
                "winkler90":mean(hi-lo+20*max(0.,lo-y,y-hi) for y,_,lo,hi in triples)}
    all_stats={arm:{"answer_count":len(rows[arm]),"all":stats(arm,common),
                    "by_horizon":{str(h):stats(arm,[k for k in common if k[1]==h]) for h in HORIZONS}}
               for arm in ALL}
    incumbent=all_stats["online_raw"]
    eligible=[]
    for arm,a in all_stats.items():
        if arm=="online_raw":continue
        if (a["all"]["winkler90"]<=0.95*incumbent["all"]["winkler90"]
                and .87<=a["all"]["coverage90"]<=.93
                and a["answer_count"]>=incumbent["answer_count"]
                and all(a["by_horizon"][str(h)]["winkler90"]<=1.10*incumbent["by_horizon"][str(h)]["winkler90"] for h in HORIZONS)):
            eligible.append(arm)
    selected=min(eligible,key=lambda a:all_stats[a]["all"]["winkler90"]) if eligible else "online_raw"
    return {"target_slots":slots,"observed_targets":observed,"jointly_answered":len(common),"methods":all_stats,
            "selected_before_held":selected,"selection_gate":"Latter half DEV only: >=5% lower pooled Winkler than original raw, pooled coverage87–93%, answer support no reduction, every horizon interval score no >10% deterioration. Choose best eligible pooled Winkler, otherwise preserve online_raw. All alternatives frozen and reported on held; no held-based switch.",
            "start_origin":start,"limits":"One exposed DEV series. No population claim or formal conformal guarantee."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args();raw=args.input.read_bytes();a=evaluate(json.loads(raw))
    a["input_sha256"]=hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(a,indent=2)+"\n")

if __name__=="__main__":
    main()
