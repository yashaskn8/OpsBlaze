"""Authored literal 18-channel bounded temporal oracle; no natural holdout data."""
import json
import math
import numpy as np
from scripts.genesis29_enriched_survival import extra_features,EXTRA,N_RAW

def units(x,col):
    return math.log1p(max(x,0)) if col<N_RAW else max(x,0)/100

def literal(rows, origin):
    sn,md,day,raw=rows[origin]
    # Walk explicit same-model epoch within same serial, not across model switch.
    first=origin
    while first>0 and rows[first-1][0]==sn and rows[first-1][1]==md:first-=1
    by_day={rows[i][2]:rows[i][3] for i in range(first,origin+1)}
    out=[]
    for j,value in enumerate(raw):
        valid=value>=0;cur=units(float(value),j)
        change=[];flags=[]
        for lag in (1,3):
            old=by_day.get(day-lag)
            ok=valid and old is not None and old[j]>=0
            change.append(cur-units(float(old[j]),j) if ok else 0)
            flags.append(float(ok))
        lo=hi=cur;count=0
        for lag in range(1,8):
            old=by_day.get(day-lag)
            if not valid or old is None or old[j]<0:break
            q=units(float(old[j]),j)
            lo=min(lo,q);hi=max(hi,q);count+=1
        exc=cur-lo if j<N_RAW else hi-cur
        out.extend([cur,float(not valid),change[0],flags[0],change[1],flags[1],exc,count])
    return np.asarray(out,dtype=np.float64)

rng=np.random.default_rng(29077)
counts={"panels":128,"exact_within_float_tolerance":0,"origins":0,"values":0,"max_abs_error":0.}
for i in range(counts["panels"]):
    rows=[]
    for sn in range(int(rng.integers(3,9))):
        model=0
        for t in range(17):
            if rng.random()<.1:model+=1
            if rng.random()<.18:continue
            values=rng.integers(0,10000,len(EXTRA)).astype(np.float32)
            values[N_RAW:]=rng.integers(0,255,len(EXTRA)-N_RAW)
            values[rng.random(len(EXTRA))<.2]=-1
            rows.append((sn,model,t,values))
    d={"sn":np.array([r[0] for r in rows]),"model":np.array([r[1] for r in rows]),
       "day":np.array([r[2] for r in rows]),"extra":np.stack([r[3] for r in rows])}
    actual=extra_features(d,np.arange(len(rows)))
    oracle=np.stack([literal(rows,j) for j in range(len(rows))])
    counts["origins"]+=len(rows);counts["values"]+=actual.size
    counts["max_abs_error"]=max(counts["max_abs_error"],float(np.max(np.abs(actual-oracle))))
    counts["exact_within_float_tolerance"]+=np.allclose(actual,oracle,rtol=2e-6,atol=2e-5)
print(json.dumps(counts,indent=2))
assert counts["panels"]==counts["exact_within_float_tolerance"]
