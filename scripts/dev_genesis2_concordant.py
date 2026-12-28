"""Normal-assumed DEV only; never accesses the PSM held feature array or labels."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import time

import numpy as np

from backend.evaluation.concordant_innovation import ConcordantInnovation
from scripts.predict_genesis2_fast_reference import DEV_SHA, causal_fill, sha


def run(path: Path) -> dict:
    if sha(path) != DEV_SHA:
        raise ValueError("only previously exposed train-reference proxy admitted")
    with np.load(path, allow_pickle=False) as f:
        if set(f.files) != {"train","test"}:
            raise ValueError("expected feature-only DEV")
        a,b=f["train"],f["test"]
    if a.shape != (33333,25) or b.shape != (16667,25) or np.isnan(a[0]).any():
        raise ValueError("predeclared data roster mismatch")
    fit=causal_fill(a[:22222],a[0].copy())
    initial=np.median(fit,axis=0)
    cal=causal_fill(a[22222:],initial)
    dev=causal_fill(b,initial)
    start=time.process_time(); model=ConcordantInnovation.fit(fit); fit_cpu=time.process_time()-start
    start=time.process_time(); cs=model.scores(cal); ts=model.scores(dev); score_cpu=time.process_time()-start
    stats={}
    for name,c,s in zip(("sustained_level","innovation_only","concordant_onset_plus_level"),cs,ts,strict=True):
        threshold=float(np.quantile(c,.99,method="higher"))
        a,b=c>threshold,s>threshold
        stats[name]={"threshold":threshold,"calibration_flagged_points":int(a.sum()),"calibration_starts":int((a&~np.r_[False,a[:-1]]).sum()),
                     "dev_flagged_points":int(b.sum()),"dev_starts_without_truth":int((b&~np.r_[False,b[:-1]]).sum())}
    return {"source":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),"input_sha256":DEV_SHA,
            "fit_rows":len(fit),"calibration_rows":len(cal),"dev_rows":len(dev),"channels":fit.shape[1],
            "calibration":"strict > q99 separately for each predeclared score","fit_cpu_seconds":fit_cpu,
            "joint_all_three_head_cal_and_dev_cpu_seconds":score_cpu,"not_standalone_individual_head_cpu":True,
            "label_access":False,"accuracy_measurable":False,"population_scope":"previously exposed publisher train, no normal truth",
            "promotion_eligible":False,"real_world_effect_authorized":False,"heads":stats}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("dev",type=Path)
    args=p.parse_args()
    print(json.dumps(run(args.dev),indent=2,sort_keys=True,allow_nan=False))
