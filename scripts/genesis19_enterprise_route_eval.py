"""Reproduce the exposed bounded-route development controls, never field accuracy."""
from __future__ import annotations

import hashlib
import itertools
import json
import random
import statistics
import time
from pathlib import Path

import numpy as np

from backend.investigator.low_obs_rca import invert_path_delays
from scripts.genesis19_enterprise_route import bounded_route_origins

DOC = Path(__file__).resolve().parents[1] / "docs/engineering/genesis_xix"
SEED = 720317


def observed_trial(rng, kind, count):
    n = 6
    true = tuple(sorted(rng.sample(range(n), count)))
    strength = {j:rng.randint(1,8) for j in true}
    common = rng.randint(0,8)
    if kind == "instrumented":
        routes = [[0]*n] + [[int(i==j) for i in range(n)] for j in range(n)]
        composite = 12
    else:
        routes=[]
        composite=6 if kind=="sparse" else 14
    for _ in range(composite):
        cols = rng.sample(range(n),rng.randint(1,4))
        routes.append([int(i in cols) for i in range(n)])
    if kind=="aliases":
        for row in routes:
            row[1]=row[0]
    y=[common+sum(row[j]*strength[j] for j in true)+rng.randint(-1,1) for row in routes]
    return routes,y,true


def table():
    rng=random.Random(SEED)
    panels={}
    times=[]
    cases=[]
    for kind,count in itertools.product(("instrumented","sparse","aliases"),range(3)):
        cells=dict(n=0, exact_unique=0, wrong_unique=0, covered=0, abstained=0,
                   empty_model=0, legacy_90pct_exact=0, legacy_single_top1=0,
                   min_squared_error_exact=0)
        for _ in range(24):
            routes,y,truth=observed_trial(rng,kind,count)
            lo=[v-1 for v in y]
            hi=[v+1 for v in y]
            at=time.perf_counter_ns()
            fits=bounded_route_origins(routes,lo,hi)
            times.append((time.perf_counter_ns()-at)/1e6)
            cells['n']+=1
            cells['empty_model']+=not fits.possible_supports
            cells['covered']+=truth in fits.possible_supports
            cells['exact_unique']+=fits.possible_supports==(truth,)
            cells['wrong_unique']+=len(fits.possible_supports)==1 and truth not in fits.possible_supports
            cells['abstained']+=len(fits.possible_supports)!=1
            # XVIII profile accepts only nonnegative excess; clip negative measured excess
            # for this comparator explicitly; new interval inputs retain negative readings.
            sx=invert_path_delays(np.asarray(routes),np.maximum(y,0))
            top=max(range(6),key=lambda i:sx.get(i,0)) if sx else None
            topgroup=tuple(sorted(i for i,val in sx.items() if val>=0.9*max(sx.values()))) if sx else ()
            cells['legacy_90pct_exact']+=topgroup==truth
            cells['legacy_single_top1']+=count==1 and top in truth
            # Stronger matched point estimator on identical permissible family (all integer
            # coefficient vectors plus intercept). Equal minimum SSEs retain first solution:
            # smaller support then lexical order, explicitly a point convention, not proof.
            A=np.array(routes,dtype=int)
            Y=np.array(y,dtype=int)
            bestloss=None
            best=None
            for k in range(3):
                for cols in itertools.combinations(range(6),k):
                    coeff=np.array(list(itertools.product(range(1,9),repeat=k)),dtype=int).reshape(8**k,k)
                    residual=Y[:,None] - A[:,list(cols)] @ coeff.T
                    intercept=np.clip(np.rint(np.mean(residual,axis=0)),0,8).astype(int)
                    minloss=int(np.square(residual-intercept).sum(axis=0).min())
                    if bestloss is None or minloss<bestloss:
                        bestloss,best=minloss,cols
            cells['min_squared_error_exact']+=truth==best
            cases.append([kind,count,routes,lo,hi,list(truth),fits.possible_supports])
        panels[kind+":"+str(count)]=cells
    return dict(
        scope="EXPOSED_GENERATED_CONTROLS_NOT_ENTERPRISE_VALIDATION",
        candidate="exhaustive admissible integer supports; no runtime integration, no certification",
        realized_error="Each measured time differs from simulated noiseless time by <=1 tick.",
        legacy_group_caution="Threshold alternatives scored as a set-proposal comparator; original XVIII profile assumes single origin, does not estimate simultaneous roots.",
        seed=SEED, protocol_sha256=hashlib.sha256((DOC/"enterprise_route_protocol.json").read_bytes()).hexdigest(),
        cases_sha256=hashlib.sha256(json.dumps(cases,separators=(",",":")).encode()).hexdigest(),
        panels=panels,
        median_ms=round(statistics.median(times),4), p95_ms=round(float(np.quantile(times,.95)),4),
        p99_ms=round(float(np.quantile(times,.99)),4),
    )


if __name__ == "__main__":
    print(json.dumps(table(),sort_keys=True,indent=2))
