"""Optional research replay. Works with daily compact, manifest-bound Drive Stats panels.

One predeclared candidate; principal horizon three days. Only a local evaluator
may supply a fresh scored panel, after development and calibration are frozen.
No files are acquired here. No estimator is deserialized from untrusted input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pickle
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import sklearn
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score

from scripts import genesis18_backblaze_alerts as al
from scripts import genesis18_backblaze_fit as fit
from scripts.genesis19_backblaze_state import state_features

H=3
SPLITS={"train":("2025-01-01",20,1),"dev":("2025-03-18",14,1),
        "cal":("2025-05-01",14,2),"exposed":("2025-08-18",14,3),"final":("2025-11-17",14,4)}
NAMES=("hgb","logistic","growth","state_hgb")
BATCH=32768


def dates(split):
    first,n,_=SPLITS[split]; base=date.fromisoformat(first)
    return [(base+timedelta(i)).isoformat() for i in range(n)]


def panel(cache,split):
    """Validate each immutable private file before consuming; retain only aggregate provenance."""
    ds=dates(split); q=SPLITS[split][2]
    url=f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_2025.zip"
    required=["date","serial_number","model","capacity_gb","failure",*fit.SMART_COLS]
    tables=[]; manifest=[]
    for day in ds:
        path=cache/(day+".parquet"); source=json.loads((cache/(day+".json")).read_text())
        if (source["url"]!=url or Path(source["member"]).name!=day+".csv"
            or fit.sha(path)!=source["parquet_sha256"]): raise ValueError("source mismatch")
        t=pq.read_table(path,columns=required,use_threads=False)
        if (len(t)!=source["rows"] or any(c.null_count for c in t.columns)
                or not pc.all(pc.equal(t["date"],day)).as_py()
                or pc.sum(t["failure"]).as_py()!=source["failures"]):
            raise ValueError("member content mismatch")
        manifest.append(source); tables.append(t)
    t=pa.concat_tables(tables); del tables
    encoded_date, encoded_sn, encoded_md = [pc.dictionary_encode(t[k]).combine_chunks() for k in required[:3]]
    # date is first in required. Preserve source-local first-occurrence ID codes.
    day=np.asarray([ds.index(v) for v in encoded_date.dictionary.to_pylist()],dtype=np.int16)[encoded_date.indices.to_numpy()]
    s=encoded_sn.indices.to_numpy(); order=np.lexsort((day,s))
    raw=np.empty((len(day),11),np.float32)
    for i,k in enumerate(fit.SMART_COLS):raw[:,i]=t[k].to_numpy()[order]
    return dict(day=day[order],sn=s[order],model=encoded_md.indices.to_numpy()[order],
                failure=t["failure"].to_numpy()[order],raw=raw,cap=t["capacity_gb"].to_numpy()[order],
                serials=encoded_sn.dictionary.to_pylist(),models=encoded_md.dictionary.to_pylist(),
                days=len(ds),manifest=manifest)


def matrix(d,rows,state):
    n=80 if state else 51
    out=np.empty((len(rows),n),np.float32)
    for start in range(0,len(rows),BATCH):
        ix=slice(start,start+BATCH); at=rows[ix]; out[ix,:51]=fit.features(d,at)
        if state: out[ix,51:]=state_features(d,at)
    return out


def train(d):
    pop=fit.cohort(d,H); y=pop["target"]; rows=pop["rows"]
    devmask=np.random.default_rng(17+H).random(len(d["serials"]))<.2
    devmask[d["sn"][pop["events"]]]=True
    sel=(y>=0)&devmask[d["sn"][rows]]
    x=matrix(d,rows[sel],True); y=y[sel]
    kw=dict(max_depth=5,max_iter=180,learning_rate=.06,l2_regularization=5,random_state=17)
    # Match the XVIII comparator's contiguous 51-column training representation.
    old=np.ascontiguousarray(x[:,:51]); mu,sd=old.mean(0),np.maximum(old.std(0),1e-6)
    lr=LogisticRegression(C=.2,max_iter=300).fit((old-mu)/sd,y)
    base=HistGradientBoostingClassifier(**kw).fit(old,y)
    current=HistGradientBoostingClassifier(**kw).fit(x,y)
    return dict(state_hgb=current,hgb=base,logistic=lr,mu=mu,sd=sd,
                prevalence=float(pop["target"][pop["target"]>=0].mean()))


def forecast(d,models,pop):
    rows=pop["rows"]; out={k:np.empty(len(rows),np.float32) for k in NAMES}
    for start in range(0,len(rows),BATCH):
        ix=slice(start,start+BATCH); at=rows[ix]; x=matrix(d,at,True); old=x[:,:51]
        out["growth"][ix]=np.clip(.05*old[:,46]+.03*old[:,47]+.005*old[:,45],0,.99)
        out["logistic"][ix]=expit(models["logistic"].decision_function((old-models["mu"])/models["sd"])+np.log(.2))
        for k,a in (("hgb",old),("state_hgb",x)):
            r=models[k].predict_proba(a)[:,1].clip(1e-7,1-1e-7)
            out[k][ix]=expit(np.log(r/(1-r))+np.log(.2))
    return out


def source_id():
    from scripts import genesis19_backblaze_state as st
    return {Path(m.__file__).name:fit.sha(Path(m.__file__)) for m in (al,fit,st)} | {Path(__file__).name:fit.sha(Path(__file__))}


def write_exact(p,data):
    enc=json.dumps(data,sort_keys=True,allow_nan=False,indent=2)+"\n"
    if p.exists():
        if p.read_text(encoding="utf-8")!=enc:raise ValueError("freeze differs from existing file")
    else:
        with p.open("x",encoding="utf-8",newline="\n") as f:f.write(enc)


def ev(d,pop,models,p,cuts,prior):
    result={}; seen,known=prior
    new_sn=np.array([k not in seen for k in d["serials"]])
    new_md=np.array([k not in known for k in d["models"]])
    groups={"all":np.ones(len(d["sn"]),bool),"device_disjoint":new_sn[d["sn"]],"model_disjoint":new_md[d["model"]]}
    for g,keep in groups.items():
        methods={}; hits={}
        for k in NAMES:methods[k],hits[k]=al.evaluate(d,pop,p[k],cuts[k],H,models["prevalence"],keep)
        result[g]=dict(methods=methods,paired_against_state=al.compare(hits,"state_hgb"))
    return dict(groups=result,source=d["manifest"],devices=len(d["serials"]),rows=len(d["day"]),
                first_failures=len(pop["events"]),administratively_censored=pop["right"],horizon_days=H,
                new_devices=int(new_sn.sum()),new_models=int(new_md.sum()),promotion_eligible=False)


def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--daily-cache",type=Path,required=True)
    ap.add_argument("--receipts",type=Path,required=True)
    ap.add_argument("--evaluate",choices=("exposed","final"),help="evaluate ONLY after recreating a previously frozen fit and policy")
    args=ap.parse_args(); c=args.daily_cache; r=args.receipts; r.mkdir(exist_ok=True,parents=True)
    fr=r/"freeze.json"
    if args.evaluate and not fr.is_file():raise RuntimeError("run fitting and calibration first")
    d=panel(c,"train"); seen=set(d["serials"]); known=set(d["models"]); sources={"train":d["manifest"]}
    m=train(d); del d
    d=panel(c,"dev"); sources["dev"]=d["manifest"]; seen.update(d["serials"]);known.update(d["models"])
    pop=fit.cohort(d,H); p=forecast(d,m,pop); mask=pop["target"]>=0
    dev={k:float(average_precision_score(pop["target"][mask],score[mask])) for k,score in p.items()}
    print("development average precision",dev,flush=True); del d,pop,p
    d=panel(c,"cal"); sources["cal"]=d["manifest"]; seen.update(d["serials"]);known.update(d["models"])
    pop=fit.cohort(d,H);p=forecast(d,m,pop); cuts={k:al.calibrate(pop["target"],p[k]) for k in NAMES}
    del d,pop,p
    document=dict(sources=sources,model=hashlib.sha256(pickle.dumps(m,protocol=5)).hexdigest(),
                  sources_sha256=source_id(),development_ap=dev,prior=m["prevalence"],cuts=cuts,
                  versions=[np.__version__,pa.__version__,sklearn.__version__],horizon_days=H,
                  candidate="rolling-activation-boosting-v1",final="2025-11-17..30",
                  candidate_choice="predeclared, not selected by final results",promotion_eligible=False)
    write_exact(fr,document)
    print("FROZEN",fit.sha(fr),flush=True)
    if args.evaluate:
        d=panel(c,args.evaluate); pop=fit.cohort(d,H);p=forecast(d,m,pop)
        out=ev(d,pop,m,p,cuts,(seen,known));out["freeze_sha256"]=fit.sha(fr)
        out["population"]="EXPOSED_REGRESSION_ONLY" if args.evaluate=="exposed" else "CHRONOLOGICAL_HOLDOUT"
        write_exact(r/(args.evaluate+".json"),out)


if __name__=="__main__": main()
