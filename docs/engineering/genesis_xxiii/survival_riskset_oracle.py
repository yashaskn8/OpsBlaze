"""Authored randomized risk-set oracle. No external or natural labels."""
import json
import numpy as np
from scripts.genesis23_survival import periods, strict_cohort

rng=np.random.default_rng(47201923)
stats={"panels":144,"exact_periods":0,"positive_retention":0,"negative_subset":0,
       "oracle_periods":0,"oracle_positive":0,"exact_evaluation_calendar":0,"oracle_evaluation_origins":0}
for i in range(stats["panels"]):
    rec=[]
    for sn in range(int(rng.integers(4,15))):
        model=0; when=int(rng.integers(1,18))
        for day in range(17):
            if rng.random()<.07:model+=1
            if rng.random()<.18:continue
            rec.append((sn,model,day,int(day==when and rng.random()<.8)))
    a=np.array(rec,np.int32)
    d={"sn":a[:,0],"model":a[:,1],"day":a[:,2].astype(np.int16),"failure":a[:,3],"days":17}
    epochs=[]
    for j,(sn,m,t,y) in enumerate(rec):
        if not epochs or epochs[-1][-1][1:3]!=(sn,m):epochs.append([])
        epochs[-1].append((j,sn,m,t,y))
    oracle=set(); evaluation={}
    for ep in epochs:
        first=min((r[3] for r in ep if r[4]),default=10**9)
        days={r[3] for r in ep}
        for j,_s,_m,t,_y in ep:
            if t>=first:continue
            if t<14:
                evaluation[j]=1 if first-t<=3 else (0 if all(t+k in days for k in (1,2,3)) else -1)
            for k in (1,2,3):
                if t+k not in days:break
                hit=int(t+k==first);oracle.add((j,k,hit))
                if hit:break
    (r,k,y),_=periods(d,sampling=1,seed=1); got=set(zip(r.tolist(),k.tolist(),y.tolist()))
    eligible=strict_cohort(d)
    stats["exact_evaluation_calendar"]+=dict(zip(eligible["rows"].tolist(),eligible["target"].tolist()))==evaluation
    stats["oracle_evaluation_origins"]+=len(evaluation)
    stats["exact_periods"]+=got==oracle
    stats["oracle_periods"]+=len(oracle); stats["oracle_positive"]+=sum(q[2] for q in oracle)
    (r,k,y),_=periods(d,sampling=.025,seed=i+878);sample=set(zip(r.tolist(),k.tolist(),y.tolist()))
    stats["positive_retention"]+={q for q in sample if q[2]}=={q for q in oracle if q[2]}
    stats["negative_subset"]+=sample<=oracle
print(json.dumps(stats,indent=2))
assert all(stats[k]==stats["panels"] for k in ("exact_periods","positive_retention","negative_subset","exact_evaluation_calendar"))
