"""Literal authored trajectory enumeration oracle; no natural evaluation outcomes."""
import json
import math
import numpy as np
from scripts.genesis25_degradation_rank import degradation, CHANNELS

def literal(d,r):
    raw=d["raw"]; sn=d["sn"]; md=d["model"]; day=d["day"]
    out=[]
    for ch in CHANNELS:
        cur=float(raw[r,ch]);lev=math.log1p(max(cur,0))
        recent_exp=recent=older_exp=older_sum=count=last=onset=reset=0.
        for lag in range(1,8):
            a,b=r-lag,r-lag+1
            if a<0 or sn[a]!=sn[b] or md[a]!=md[b] or day[b]!=day[a]+1:break
            x,y=float(raw[a,ch]),float(raw[b,ch])
            if min(x,y)<0:break
            if y<x:
                reset=1.;break
            positive=y>x
            val=(math.log1p(y)-math.log1p(x)) if positive else 0.
            if positive:
                count+=1
                if last==0:last=lag
            if lag==1:
                recent_exp=1.;recent=val;onset=float(positive and x==0)
            else:
                w=2**(-(lag-2)/3)
                older_exp+=w;older_sum+=w*val
        earlier=older_sum/older_exp if older_exp else 0.
        accel=recent-earlier if recent_exp and older_exp else 0.
        static=float(cur>0 and recent_exp+older_exp>0 and count==0)
        out.append([lev,float(cur<0),recent_exp,recent,older_exp,earlier,accel,count,last,onset,reset,static])
    a=np.array(out,dtype=float)
    common=[sum(a[:,7]>0),sum(a[:,3]>0),sum(a[:,9]),sum(a[:,11]),sum(a[:,1]),sum(a[:,10]),
            max(a[:,3]),sum(a[:,3]),sum(np.maximum(a[:,6],0)),max(a[:,5])]
    age,temp=float(raw[r,1]),float(raw[r,7]);temp_ok=0<temp<110
    prior=float(raw[max(r-1,0),7])
    tp=r>0 and sn[r-1]==sn[r] and md[r-1]==md[r] and day[r-1]+1==day[r] and temp_ok and 0<prior<110
    context=[math.log1p(max(age,0)),float(age<0),temp if temp_ok else 0,float(not temp_ok),temp-prior if tp else 0,float(tp),math.log1p(max(float(d["cap"][r]),0))]
    return np.r_[a.ravel(),common,context]

rng=np.random.default_rng(8302425)
counts={"panels":144,"matched_panels":0,"checked_origins":0,"max_abs_error":0.0}
for j in range(counts["panels"]):
    rows=[]
    for serial in range(int(rng.integers(3,9))):
        model=0
        for day in range(17):
            if rng.random()<.1:model+=1
            if rng.random()<.2:continue
            raw=rng.integers(0,1000,11).astype(np.float32)
            raw[rng.random(11)<.2]=-1
            rows.append((serial,model,day,raw,int(rng.integers(1,1000))))
    d={"sn":np.array([r[0] for r in rows]),"model":np.array([r[1] for r in rows]),
       "day":np.array([r[2] for r in rows]),"raw":np.stack([r[3] for r in rows]),"cap":np.array([r[4] for r in rows])}
    at=np.arange(len(rows));got=degradation(d,at);expected=np.stack([literal(d,i) for i in at])
    counts["checked_origins"]+=len(at)
    err=float(np.max(np.abs(got-expected)))
    counts["max_abs_error"]=max(err,counts["max_abs_error"])
    counts["matched_panels"]+=np.allclose(got,expected,rtol=2e-6,atol=2e-5)
print(json.dumps(counts,indent=2))
assert counts["panels"]==counts["matched_panels"]
