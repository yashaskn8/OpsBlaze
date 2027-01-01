"""Literal randomized competing-observation calendar oracle; no natural test labels."""
import json
import numpy as np
from scripts.genesis23_survival import strict_cohort
from scripts.genesis26_competing_observation import observation_periods, observed_gap_truth

rng=np.random.default_rng(46320926)
out={"panels":160,"exact_risksets":0,"exact_gap_truth":0,"exact_unresolved_link":0,
     "oracle_periods":0,"oracle_first_gaps":0,"oracle_eval_origins":0,"dated_positive_with_gap":0}
for j in range(out["panels"]):
    records=[]
    for sn in range(int(rng.integers(4,18))):
        md=0;f=int(rng.integers(0,16))
        for day in range(15):
            if rng.random()<.07:md+=1
            if rng.random()<.21:continue
            records.append((sn,md,day,int(day==f and rng.random()<.75)))
    a=np.array(records,np.int32)
    d={"sn":a[:,0],"model":a[:,1],"day":a[:,2].astype(np.int16),"failure":a[:,3],"days":15}
    groups=[]
    for i,(sn,md,day,fail) in enumerate(records):
        if not groups or groups[-1][-1][1:3]!=(sn,md):groups.append([])
        groups[-1].append((i,sn,md,day,fail))
    oracle=set();truth={};labels={}
    for group in groups:
        seen={r[3] for r in group}
        first=min((r[3] for r in group if r[4]),default=9999)
        for i,_s,_m,t,_f in group:
            if t>=first:continue
            gap=False
            for k in (1,2,3):
                u=t+k
                if u>=15:break
                if u not in seen:
                    oracle.add((i,k,1));gap=True;break
                oracle.add((i,k,0))
                if u==first:break
            if t<12:
                truth[i]=gap
                labels[i]=1 if first-t<=3 else (-1 if gap else 0)
    (r,k,y),meta=observation_periods(d,sampling=1)
    got=set(zip(r.tolist(),k.tolist(),y.tolist()))
    out["exact_risksets"]+=got==oracle
    out["oracle_periods"]+=len(oracle);out["oracle_first_gaps"]+=sum(q[-1] for q in oracle)
    pop=strict_cohort(d);actual=observed_gap_truth(d,pop["rows"])
    out["exact_gap_truth"]+=dict(zip(pop["rows"].tolist(),actual.tolist()))==truth
    out["exact_unresolved_link"]+=dict(zip(pop["rows"].tolist(),pop["target"].tolist()))==labels
    out["oracle_eval_origins"]+=len(truth)
    out["dated_positive_with_gap"]+=sum(labels[i]==1 and v for i,v in truth.items())
print(json.dumps(out,indent=2))
assert all(out[k]==out["panels"] for k in ("exact_risksets","exact_gap_truth","exact_unresolved_link"))
