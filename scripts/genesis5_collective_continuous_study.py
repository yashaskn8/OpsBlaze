"""Predeclared independent C3 synthetic development panel."""
import hashlib
import json
import time
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

from scripts import genesis5_collective as c1
from scripts import genesis5_collective_continuous as c3

SEED=716250297
RHO=(0.,.5,.9,.98)
N_FIT=N_CAL=99
N_QUERY=128
SCENARIOS=("healthy","benign_step","localized_collapse","opposing_shift","adverse_increase","common_plus_adverse")
PIN="46f688ac7b2b699b552bf277da727a13f77d0145eb9ba19cb8bdb4773efc7699"
OLD_PIN="fecb391393bd937a76e27866eb004524d4ad7358b5c49d79cc6b98462b8d4f0c"
MASKS=((0,1,2,3),(0,1),(2,3))
METHODS=("candidate","matched_single","max_family","mean_family","joint","journal_only","trace_only",
         "volume_only","adverse_only",*c3.FEATURES,"c1_cal","c1_raw")


def generate(rng,rho,scenario):
    innovations=rng.standard_normal((180,3))
    latent=innovations.copy()
    for k in range(1,180):
        latent[k]=rho*latent[k-1]+np.sqrt(1-rho*rho)*innovations[k]
    base=np.exp(rng.normal(np.log([18.,30.]),.35))
    rate=base*np.exp(.7*(.84*latent[:,[0]]+np.sqrt(1-.84**2)*latent[:,1:])-.245)
    adverse=np.broadcast_to(rng.uniform(.015,.055,size=(1,2)),(180,2)).copy()
    typed=rng.choice([1.,.98,.73],size=2,p=[.45,.25,.30])
    s=int(rng.integers(2))
    amp=rng.uniform(.3,.65)
    if scenario=="benign_step":
        rate[120:]*=rng.uniform(1.35,2.05)
    elif scenario=="localized_collapse":
        rate[120:,s]*=amp
    elif scenario=="opposing_shift":
        rate[120:,s]*=rng.uniform(.55,.85)
        rate[120:,1-s]*=rng.uniform(1.2,1.55)
    elif scenario=="adverse_increase":
        adverse[120:,s]+=rng.uniform(.07,.23)
    elif scenario=="common_plus_adverse":
        rate[120:]*=rng.uniform(1.25,1.75)
        adverse[120:,s]+=rng.uniform(.04,.17)
    a=np.zeros((180,6))
    for i,(n,e,k) in enumerate(((0,1,4),(2,3,5))):
        a[:,n]=rng.poisson(rate[:,i])
        a[:,k]=rng.binomial(a[:,n].astype(int),typed[i])
        a[:,e]=rng.binomial(a[:,k].astype(int),adverse[:,i])
    return a


def hide(a,mask):
    b=a.copy()
    for i,cols in enumerate(((0,1,4),(2,3,5))):
        if 2*i not in mask:
            b[:,cols]=np.nan
    return b


def info(a):
    v=c3.contrasts(a[:120],a[120:])
    old=c1.score(a[:120],a[120:])["scores"]["candidate"]
    return v,old


def methods(model,v,old):
    s=c3.scores(model,v)
    return {**s,"c1_cal":old,"c1_raw":old}


def rank(x,ref):
    if x is None or len(ref)<19:
        return None
    # Conservative observed-calibration tie rank.
    count=sum(v is None or v>=x for v in ref)
    return 1-(1+count)/(1+len(ref))


def data():
    fit={}; cal={}; query=[]
    for j,rho in enumerate(RHO):
        for step,n,target in ((0,N_FIT,fit),(1,N_CAL,cal)):
            rng=np.random.default_rng(np.random.SeedSequence([SEED,step,j]))
            target[j]=[generate(rng,rho,"healthy") for _ in range(n)]
        for si,scenario in enumerate(SCENARIOS):
            rng=np.random.default_rng(np.random.SeedSequence([SEED,2,j,si]))
            for i in range(N_QUERY):
                a=generate(rng,rho,scenario)
                mask=(*MASKS,())[int(rng.choice(4,p=[.76,.10,.10,.04]))]
                v,old=info(hide(a,mask))
                query.append((j,si,i,mask,v,old))
    return fit,cal,query


def fitcal(fit,cal):
    x=[c3.contrasts(a[:120],a[120:]) for a in fit]
    start=time.process_time()
    m=c3.fit_normals(x,[str(i) for i in range(len(x))])
    fit_cpu=time.process_time()-start
    # Full-mask calibration, projected once per group into each fixed mask.
    # The same capture never contributes twice to a conditional rank.
    refs={}
    for mask in MASKS:
        rows=[methods(m,*info(hide(a,mask))) for a in cal]
        refs[mask]={k:[row[k] for row in rows] for k in METHODS}
    return m,refs,fit_cpu


def evaluate(model,refs,rows):
    data=[]
    for j,si,i,mask,x,old in rows:
        raw=methods(model,x,old)
        if mask:
            rank_scores={k:rank(raw[k],refs[mask][k]) for k in METHODS}
            rank_scores["c1_raw"]=old
        else:
            rank_scores={k:None for k in METHODS}
        data.append((j,si,i,raw,rank_scores))
    return data


def metrics(rows):
    truth=np.array([r[1]>=2 for r in rows],bool)
    out={}
    for k in METHODS:
        s=np.array([r[4][k] if r[4][k] is not None else np.nan for r in rows])
        u=np.array([r[3][k] if r[3][k] is not None else np.nan for r in rows])
        available=np.isfinite(s)
        predicted=available & (s>=.95)
        tp=int((truth & predicted).sum())
        fp=int((~truth & predicted).sum())
        p,n=int(truth.sum()),int((~truth).sum())
        out[k]={"population":len(rows),"positives":p,"negatives":n,
                "tp":tp,"fp":fp,"availability":float(available.mean()),
                "recall":tp/p if p else None,"fpr":fp/n if n else None,
                "precision":tp/(tp+fp) if tp+fp else None,
                "f1":2*tp/(p+tp+fp) if p else None,
                "average_precision":float(average_precision_score(truth,np.where(available,s,-1))) if p and n else None,
                "raw_average_precision":float(average_precision_score(truth,np.where(np.isfinite(u),u,-1))) if p and n else None}
    return out


def summary(rows):
    return {"all":metrics(rows),"regime":{str(rho):metrics([r for r in rows if r[0]==j]) for j,rho in enumerate(RHO)},
            "scenario":{name:metrics([r for r in rows if r[1]==i]) for i,name in enumerate(SCENARIOS)}}


def interval(rows,control):
    # Stratum-preserving independent-trajectory bootstrap. Descriptive uncertainty
    # conditional on the one frozen fit/cal archive.
    rng=np.random.default_rng(1138276)
    strata=[np.array([i for i,r in enumerate(rows) if r[0]==j and r[1]==s]) for j in range(4) for s in range(6)]
    truth=np.array([r[1]>=2 for r in rows],bool)
    vals=[]
    for k in ("candidate",control):
        vals.append(np.array([r[4][k] if r[4][k] is not None else -1. for r in rows]))
    diff=[]
    for _ in range(1000):
        ii=np.concatenate([rng.choice(x,size=len(x)) for x in strata])
        diff.append(average_precision_score(truth[ii],vals[0][ii])-average_precision_score(truth[ii],vals[1][ii]))
    return np.quantile(diff,[.025,.975]).tolist()


def cost(model,refs):
    # All scorers receive the same raw 180x6 counts, including extraction and
    # their frozen (shared-budget) calibration rank. Warm, interleaved calls.
    rng=np.random.default_rng(881610)
    timers={k:[] for k in METHODS}
    allowed={"journal_only":(0,1),"trace_only":(2,3),"volume_only":(0,2),"adverse_only":(1,3),
             **{name:(i,) for i,name in enumerate(c3.FEATURES)}}
    for j in range(128):
        a=generate(rng,RHO[j%4],SCENARIOS[j%6])
        keys=tuple(timers)
        for k in keys[j%len(keys):]+keys[:j%len(keys)]:
            start=time.perf_counter()
            if k.startswith("c1_"):
                result=c1.score(a[:120],a[120:])["scores"]["candidate"]
            else:
                result=c3.score(model,c3.contrasts(a[:120],a[120:]),
                                "candidate" if k in allowed else k,allowed.get(k,(0,1,2,3)))
            if k!="c1_raw":
                rank(result,refs[MASKS[0]][k])
            timers[k].append((time.perf_counter()-start)*1000)
    return {k:{"calls":len(v),"p50_ms":float(np.median(v)),"p95_ms":float(np.quantile(v,.95))} for k,v in timers.items()}


def main():
    for name,digest in (("genesis5_collective.py",OLD_PIN),("genesis5_collective_continuous.py",PIN)):
        if hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()!=digest:
            raise ValueError("frozen source mismatch")
    fit,cal,query=data()
    m,refs,fit_cpu=fitcal(sum(fit.values(),[]),sum(cal.values(),[]))
    pooled=evaluate(m,refs,query)
    if any(r[3]["candidate"] is not None and not np.isclose(r[3]["candidate"],r[3]["matched_single"],rtol=1e-14,atol=1e-14) for r in pooled):
        raise ValueError("matching flat counterexample")
    # Matched regime fit/cal uses synthetic latent phi as oracle metadata;
    # never imply that information is available in an operational deployment.
    oracle=[]
    for j in range(len(RHO)):
        m2,refs2,_=fitcal(fit[j],cal[j])
        oracle.extend(evaluate(m2,refs2,[r for r in query if r[0]==j]))
    p=summary(pooled)
    comparators=[k for k in METHODS if k not in ("candidate","matched_single")]
    strongest=max(comparators,key=lambda k:p["all"][k]["average_precision"])
    ci={k:interval(pooled,k) for k in sorted({strongest,"max_family"})}
    print(json.dumps({"source":PIN,"old_source":OLD_PIN,"seed":SEED,
       "synthetic_development_only":True,"fit_groups":4*N_FIT,"cal_groups":4*N_CAL,
       "independent_query_groups":len(query),"fit_cpu_s":fit_cpu,
       "pooled_mask_only":p,"oracle_regime_diagnostic":summary(oracle),
       "strongest_observed_comparator":strongest,"paired_ap_differences95":ci,
       "cost_matched_raw_counts":cost(m,refs),"gate_fixed_before_data":True},allow_nan=False,indent=2))


if __name__=="__main__":
    main()
