"""Randomized authored engineering stress, not failure prediction accuracy."""
import json
import numpy as np
from scripts.genesis18_backblaze_fit import features, _index
from scripts.genesis22_forecast_continuous import cold_view
from scripts.genesis20_warning_queue import queue

rng=np.random.default_rng(78231422)
counts={"panels":96,"exact_reset":0,"identical_prefix":0,"future_perturbation_safe":0,
        "identical_preboundary_issues":0,"matched_issue_counts":0}
for k in range(counts["panels"]):
    devices=24+int(rng.integers(40)); days=17; boundary=int(rng.integers(1,12))
    ids=np.repeat(np.arange(devices),days).astype(np.int32); day=np.tile(np.arange(days),devices).astype(np.int16)
    keep=rng.random(len(ids))>rng.uniform(0,.3)
    model=rng.integers(0,3,devices)[ids]
    model=np.where(day>=rng.integers(1,days,devices)[ids],(model+1)%3,model).astype(np.int32)
    raw=rng.integers(0,100,(len(ids),11)).astype(np.float32);raw[rng.random(raw.shape)<.2]=-1
    cap=rng.integers(100,3000,len(day),dtype=np.int32)
    d={"sn":ids[keep],"day":day[keep],"model":model[keep],"raw":raw[keep],"cap":cap[keep],"days":days}
    earlier=np.flatnonzero(d["day"]<boundary);later=np.flatnonzero(d["day"]>=boundary)
    view=cold_view(d,boundary); truncated={k:d[k][later] for k in ("sn","day","model","raw","cap")}|{"days":days}
    xw=features(d,np.arange(len(d["day"])));xc=features(view,np.arange(len(d["day"])))
    counts["exact_reset"]+=np.array_equal(xc[later],features(truncated,np.arange(len(later))))
    counts["identical_prefix"]+=np.array_equal(xw[earlier],xc[earlier])
    future=d|{"raw":d["raw"].copy()};future["raw"][later]=100000
    counts["future_perturbation_safe"]+=np.array_equal(xw[earlier],features(future,earlier))
    # Shared policy. Scores incorporate both lag and panel-history terms.
    rw=xw[:,46]+.02*xw[:,49];rc=xc[:,46]+.02*xc[:,49]
    ep=_index(d)[0]; slots=np.full(days,2)
    aw=queue(ep,d["day"],d["sn"],rw,xw[:,47],slots,change_share=True)
    ac=queue(ep,d["day"],d["sn"],rc,xc[:,47],slots,change_share=True)
    counts["identical_preboundary_issues"]+=np.array_equal(aw[d["day"][aw]<boundary],ac[d["day"][ac]<boundary])
    counts["matched_issue_counts"]+=np.array_equal(np.bincount(d["day"][aw],minlength=days),np.bincount(d["day"][ac],minlength=days))
print(json.dumps(counts,indent=2))
assert all(v==counts["panels"] for key,v in counts.items() if key!="panels")
