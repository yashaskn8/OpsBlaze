"""Balanced deterministic synthetic stress panel, not field or protected accuracy."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
from scipy.signal import lfilter
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from backend.evaluation.fast_conditional_reference import FastConditionalReference
from backend.evaluation.multivariate_residual import scalar_bridge
from backend.evaluation.normal_subspace import MultivariateQuadDetector, NormalSubspace
from backend.evaluation.sparse_support_bridge import CalibratedBridge, Reference
from scripts.genesis4_anomaly import predict as iv_predict

SEED = 202612294
NENV, WIDTH, NQUERY, REPEATS = 12, 12, 384, 2
SCENARIOS = ("normal", "benign_load", "benign_reconfigure", "singleton_level",
             "singleton_pulse", "dense_shift", "dependence_shift", "gradual_ramp",
             "constant_break", "volatility_burst")
BRIDGE = ("joint", "sparse_only", "dense_only", "constant_only")
LEGACY = ("scalar", "marginal", "dual_huber", "quad", "fast_fixed", "fast_adaptive", "iv")
ARMS = BRIDGE + LEGACY
PROTOCOL = Path("docs/engineering/titan_genesis_v/W4_SPARSE_DEV_PROTOCOL.md")


@dataclass
class Environment:
    rng: np.random.Generator
    loadings: np.ndarray
    amplitude: np.ndarray
    scale: np.ndarray
    offset: np.ndarray
    constants: np.ndarray
    rho: float

    @classmethod
    def create(cls, rng):
        return cls(rng, rng.uniform(.3,1.0,size=10)*rng.choice([-1,1],size=10),
                   rng.uniform(.15,.65,size=10), np.exp(rng.uniform(-1.,1.,size=10)),
                   rng.uniform(-20,20,size=10), rng.integers(0,2,size=2),
                   rng.uniform(.35,.85))

    def normal(self, rows):
        r = self.rng
        common = lfilter([np.sqrt(1-self.rho**2)],[1.,-self.rho],r.normal(size=rows))
        local = lfilter([np.sqrt(.84)],[1.,-.4],r.normal(size=(rows,10)),axis=0)
        x = .7*local+common[:,None]*self.loadings
        x += np.sin(np.arange(rows)[:,None]/r.uniform(9,24)+r.uniform(0,6,size=10))*self.amplitude
        # Small ordinary bursts and regime changes; all are normal by design.
        x += .7 * (r.random((rows,10)) < .012) * r.standard_t(4,size=(rows,10))
        k = int(r.integers(rows//4,rows//2))
        x[k:k+rows//6] += r.uniform(.35,1.2)*self.loadings
        return np.column_stack((x*self.scale+self.offset,np.broadcast_to(self.constants,(rows,2))))

    def capture(self, scenario):
        r = self.rng
        x = self.normal(NQUERY)
        y = np.zeros(NQUERY,dtype=bool)
        start=int(r.integers(96,192))
        dur=int(r.integers(12,81))
        sign=float(r.choice([-1,1])); ch=int(r.integers(10))
        stop=start+dur
        if scenario == "normal":
            return x,y
        if scenario == "benign_load":
            x[start:] += np.column_stack((
                np.linspace(0,r.uniform(1.0,2.5),NQUERY-start)[:,None]*self.loadings*self.scale,
                np.zeros((NQUERY-start,2))))
            return x,y
        if scenario in ("benign_reconfigure","constant_break"):
            target = int(r.integers(10,12))
            dur=int(r.integers(6,65)); stop=start+dur
            x[start:stop,target] = 1-x[start:stop,target]
            if scenario == "constant_break":
                y[start:stop] = True
            return x,y
        if scenario == "singleton_level":
            x[start:stop,ch] += sign*r.uniform(1.,2.5)*self.scale[ch]
        elif scenario == "singleton_pulse":
            dur=int(r.integers(1,6));stop=start+dur
            x[start:stop,ch] += sign*r.uniform(4.,8.)*self.scale[ch]
        elif scenario == "dense_shift":
            chosen=r.choice(10,size=int(r.integers(4,7)),replace=False)
            x[start:stop,chosen] += sign*r.uniform(1.,2.)*self.scale[chosen]
        elif scenario == "dependence_shift":
            alternative=self.normal(NQUERY)
            x[start:stop,ch]=alternative[start:stop,ch]
        elif scenario == "gradual_ramp":
            dur=int(r.integers(40,111));stop=start+dur
            x[start:stop,ch] += sign*np.linspace(.2,3.0,dur)*self.scale[ch]
        elif scenario == "volatility_burst":
            x[start:stop,ch] += r.normal(size=dur)*r.uniform(2.,4.)*self.scale[ch]
        else:
            raise ValueError("unknown scenario")
        y[start:stop]=True
        return x,y


def legacy_score(name, model, fit, cal_first, x):
    if name == "scalar":
        return scalar_bridge(x)
    if name == "marginal":
        return model.scores(x)[:,0]
    if name == "dual_huber":
        return model.huber_drift_scores(x)
    if name == "quad":
        return model.score(x)
    if name in ("fast_fixed","fast_adaptive"):
        return model.score(x,adaptive=name=="fast_adaptive")
    if name == "iv":
        return iv_predict(fit,cal_first,x)[0]
    raise ValueError("bad arm")


def _legacy_fit(name,fit,cal):
    if name in ("marginal","dual_huber"):
        model=NormalSubspace.fit(fit)
    elif name=="quad":
        model=MultivariateQuadDetector.fit(fit,cal_history=cal[0],n_regimes=4)
    elif name in ("fast_fixed","fast_adaptive"):
        model=FastConditionalReference.fit(fit)
    else:
        model=None
    blockmax=[]
    for x in cal:
        s=legacy_score(name,model,fit,cal[0],x)
        if s.shape!=(len(x),) or not np.isfinite(s).all():
            raise ValueError("nonfinite legacy calibration scores")
        blockmax.extend(s.reshape(-1,16).max(axis=1))
    return model,float(np.quantile(blockmax,.95,method="higher"))


def _case_metrics(flags,truth):
    starts=np.flatnonzero(flags & ~np.r_[False,flags[:-1]])
    during=starts[truth[starts]]
    hit=len(during)>0
    delay=int(during[0]-np.flatnonzero(truth)[0]) if hit else None
    return {"hits":int(hit),"events":int(truth.any()),"starts":len(starts),
            "false_starts":int((~truth[starts]).sum()),"duplicates":len(during)-int(hit),
            "point_tp":int((flags&truth).sum()),"point_fp":int((flags&~truth).sum()),
            "positive_slots":int(truth.sum()),"negative_slots":int((~truth).sum()),
            "delay_samples":delay}


def _aggregate(rows):
    keys=("hits","events","starts","false_starts","duplicates","point_tp","point_fp","positive_slots","negative_slots")
    out={k:sum(r[k] for r in rows) for k in keys}
    h,e,s,tp,fp,p,n=(out[k] for k in ("hits","events","starts","point_tp","point_fp","positive_slots","negative_slots"))
    out.update(misses=e-h,strict_event_f1=2*h/(e+s) if e+s else None,
               event_recall=h/e if e else None,event_precision=h/s if s else None,
               point_f1=2*tp/(p+tp+fp) if p+tp+fp else None,point_fpr=fp/n if n else None,
               median_delay_samples=(float(np.median([r["delay_samples"] for r in rows
                                                       if r["delay_samples"] is not None])) if h else None))
    return out


def _pin(h,array):
    a=np.ascontiguousarray(array)
    h.update(str(a.shape).encode())
    h.update(a.dtype.str.encode())
    h.update(a.tobytes())


def run(path):
    rng=np.random.default_rng(SEED)
    records=defaultdict(list); fit_cost=defaultdict(float); cpu=defaultdict(float)
    wall=defaultdict(list); rank=defaultdict(lambda:defaultdict(list)); truths=defaultdict(list)
    joint_thresholds=[]
    p_hash,c_hash=hashlib.sha256(),hashlib.sha256()
    for env_index in range(NENV):
        env=Environment.create(rng)
        fit=env.normal(1536)
        cal=[env.normal(512) for _ in range(3)]
        for a in [fit,*cal]:
            _pin(c_hash,a)
        captures=[]
        for case in SCENARIOS:
            for _ in range(REPEATS):
                x,y=env.capture(case)
                captures.append((case,x,y))
                _pin(c_hash,x);_pin(c_hash,y)
                truths[env_index].append(y)
        ts=time.process_time()
        bridge=CalibratedBridge.calibrate(Reference.fit(np.split(fit,3)),cal,block_size=16)
        fit_cost["joint"]+=time.process_time()-ts
        joint_thresholds.append(bridge.thresholds.tolist())
        f={}
        for arm in LEGACY:
            ts=time.process_time()
            f[arm]=_legacy_fit(arm,fit,cal)
            fit_cost[arm]+=time.process_time()-ts
        for index,(scenario,x,y) in enumerate(captures):
            ts,w=time.process_time(),time.perf_counter()
            d=bridge.predict(x)
            cpu["joint"]+=time.process_time()-ts
            wall["joint"].append(time.perf_counter()-w)
            score=np.column_stack((d.score,d.normalized))
            predicted={a:(score[:,j],d.alert[:,j]) for j,a in enumerate(BRIDGE)}
            # Fixed roster; rotate order deterministically for timing fairness.
            order=LEGACY[index%len(LEGACY):]+LEGACY[:index%len(LEGACY)]
            for arm in order:
                model,t=f[arm]
                ts,w=time.process_time(),time.perf_counter()
                s=legacy_score(arm,model,fit,cal[0],x)
                cpu[arm]+=time.process_time()-ts
                wall[arm].append(time.perf_counter()-w)
                predicted[arm]=(s,s>t)
            for arm in ARMS:
                s,flags=predicted[arm]
                if s.shape!=(NQUERY,) or flags.shape!=s.shape or flags.dtype!=bool or not np.isfinite(s).all():
                    raise ValueError("invalid prediction roster")
                _pin(p_hash,s);_pin(p_hash,flags)
                rank[arm][env_index].append(s)
                records[arm].append(dict(env=env_index,scenario=scenario,index=index,
                                         **_case_metrics(flags,y)))
    result={}
    for arm in ARMS:
        rr=records[arm]
        stats=_aggregate(rr)
        by_env=[_aggregate([r for r in rr if r["env"]==i]) for i in range(NENV)]
        aps=[average_precision_score(np.concatenate(truths[i]),np.concatenate(rank[arm][i])) for i in range(NENV)]
        stats.update(mean_environment_ap=float(np.mean(aps)),worst_environment_event_f1=min(a["strict_event_f1"] for a in by_env),
                     environment_metrics=by_env,scenarios={c:_aggregate([r for r in rr if r["scenario"]==c]) for c in SCENARIOS})
        if arm in BRIDGE[1:]:
            stats["cost_shared_with"]="joint"
        else:
            stats.update(fit_cal_cpu_s=fit_cost[arm],issue_cpu_s=cpu[arm],
                         total_cpu_s=fit_cost[arm]+cpu[arm],
                         issue_request_wall_ms=np.percentile(wall[arm],[50,95]).tolist())
            stats["issue_request_wall_ms"]=[1000*x for x in stats["issue_request_wall_ms"]]
        result[arm]=stats
    strongest=min(ARMS[1:],key=lambda a:(-result[a]["strict_event_f1"],a))
    la,lb=(records[a] for a in ("joint",strongest))
    hit_both=[(a["delay_samples"],b["delay_samples"]) for a,b in zip(la,lb,strict=True)
              if a["delay_samples"] is not None and b["delay_samples"] is not None]
    ci_rng=np.random.default_rng(202612295)
    draws=ci_rng.integers(0,NENV,size=(2000,NENV))
    def bootstrap(arm):
        block=result[arm]["environment_metrics"]
        h=np.array([a["hits"] for a in block])
        d=np.array([a["events"]+a["starts"] for a in block])
        return 2*h[draws].sum(axis=1)/d[draws].sum(axis=1)
    boot=bootstrap("joint")-bootstrap(strongest)
    rss=Path("/proc/self/status")
    peak=int(next(z for z in rss.read_text().splitlines() if z.startswith("VmHWM:")).split()[1]) if rss.exists() else None
    body=dict(scope="synthetic mechanism stress development only",source_data_exposure=False,
              population=dict(environments=NENV,captures=NENV*len(SCENARIOS)*REPEATS,
                              events=NENV*(len(SCENARIOS)-3)*REPEATS,slots=NENV*len(SCENARIOS)*REPEATS*NQUERY),
              generator_seed=SEED,protocol_sha256=hashlib.sha256(PROTOCOL.read_bytes()).hexdigest(),
              generator_judge_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              candidate_sha256=hashlib.sha256(Path("backend/evaluation/sparse_support_bridge.py").read_bytes()).hexdigest(),
              cohort_sha256=c_hash.hexdigest(),prediction_sha256=p_hash.hexdigest(),
              strongest_event_f1_control=strongest,
              paired_joint_minus_control_f1_interval95=np.quantile(boot,[.025,.975]).tolist(),
              common_event_hits=len(hit_both),
              median_shared_delay_samples_joint_control=np.median(hit_both,axis=0).tolist() if hit_both else None,
              complete_process_peak_rss_kib=peak,results=result,shared_candidate_thresholds_by_env=joint_thresholds,
              promotion_eligible=False,real_world_effect_authorized=False)
    with path.open("x",encoding="utf8") as f:
        json.dump(body,f,indent=2,sort_keys=True,allow_nan=False)
    print(json.dumps({a:{k:r[k] for k in ("strict_event_f1","hits","false_starts","duplicates","point_f1","point_fpr",
                                          "mean_environment_ap","median_delay_samples","worst_environment_event_f1")}
                      for a,r in result.items()},indent=2))
    print("Comparator",strongest,"CI",body["paired_joint_minus_control_f1_interval95"])


if __name__=="__main__":
    if len(sys.argv)!=2:
        raise SystemExit("specify fresh output path")
    with threadpool_limits(limits=1):
        run(Path(sys.argv[1]))
