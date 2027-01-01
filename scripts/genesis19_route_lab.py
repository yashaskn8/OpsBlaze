"""Matched route/acquisition experiment: synthetic unknown strengths and shared drift.

Run from repo root. Not a benchmark on customers, traces, or real incident roots.
Only charged coarsened observations enter joint inversion. Dataset seed is public.
"""

from collections import Counter
import json
import random
import time
from numbers import Integral
from statistics import median

from scripts.genesis19_enterprise_route import bounded_route_origins
from scripts.genesis19_route_acquisition import PathRead, choose_path


def cases(seed=191304):
    rng = random.Random(seed)
    for _ in range(128):
        n = rng.randint(3,5)
        origin = tuple(sorted(rng.sample(range(n), rng.choice((0,1,1,2)))))
        strengths = {i:rng.randint(1,3) for i in origin}
        drift = rng.randint(0,2)
        err = rng.choice((0,0,1))

        def draw(n=n):
            return tuple(rng.randint(0,1) for _ in range(n))

        def response(path, drift=drift, strengths=strengths, origin=origin):
            return drift + sum(strengths[i] * path[i] for i in origin)

        past = (draw(), draw(), draw())
        obs = [response(p) + rng.randint(-err,err) for p in past]
        lower,upper=tuple(x-err for x in obs),tuple(x+err for x in obs)
        menu=tuple(PathRead(str(i),rng.randint(1,3),draw(),(0,1,2,3,4,6)) for i in range(5))
        # All potential measurements generated BEFORE planning, not by querying a label.
        readings={p.key:response(p.path)+rng.randint(-err,err) for p in menu}
        fails=rng.choice(menu).key
        yield origin,err,past,lower,upper,menu,readings,fails


def evaluate():
    rows={}
    for failure in (False,True):
        for reads,budget in ((1,3),(2,4)):
            for method in ("no_read","cheapest","myopic","available_model","one_future_outage"):
                totals=Counter()
                durations=[]
                for origin,err,routes,lo,hi,menu,recorded,failed_key in cases():
                    start=time.perf_counter()
                    opts=dict(minimum_effect=1,maximum_effect=3,max_faults=2,intercept_limit=2,
                              hypothesis_budget=64)
                    attempts=spent=missing=0
                    while method!='no_read' and attempts<reads:
                        remaining=[p for p in menu if p.cost <= budget-spent]
                        if not remaining: break
                        q=choose_path(routes,lo,hi,tuple(remaining),reads=(1 if method=="myopic" else reads-attempts),
                                      budget=budget-spent, basis="sim/fixed/ticks", menu_basis="sim/fixed/ticks",
                                      measurement_error=err, additional_outages=int(method=="one_future_outage" and not missing),
                                      **opts)
                        if q.status!='model_conditional' or q.recommendation.status=='CONDITIONAL': break
                        if method=='cheapest':
                            p=min(remaining,key=lambda x:(x.cost,x.key))
                        else:
                            key=q.recommendation.next_probe
                            if key is None: break
                            p=next(x for x in remaining if x.key==key)
                        attempts+=1
                        spent+=p.cost
                        menu=tuple(x for x in menu if x.key!=p.key)
                        if failure and p.key==failed_key:
                            missing+=1
                            continue
                        # Consume the bin, NOT the point reading or oracle parameters.
                        y=recorded[p.key]
                        assert isinstance(y,Integral)
                        a=max((c+1 for c in p.cuts if c<y),default=-err)
                        b=min((c for c in p.cuts if c>=y),default=2+2*3+err)
                        routes=(*routes,p.path)
                        lo,hi=(*lo,a-err),(*hi,b+err)
                    final=bounded_route_origins(routes,lo,hi,**opts)
                    kept=final.possible_supports
                    unique=len(kept)==1 and final.status=="complete"
                    totals.update(n=1,unique=int(unique),correct=int(unique and kept[0]==origin),
                                  wrong=int(unique and kept[0]!=origin),lost_true=int(origin not in kept),
                                  inconclusive=int(not unique),total_surviving=len(kept),
                                  reads=attempts,cost=spent,missing=missing)
                    durations.append((time.perf_counter()-start)*1000)
                rows[f"outage={failure}/reads={reads}/budget={budget}/{method}"]={
                    "counts":totals,"median_ms":median(durations)}
    return rows


if __name__ == "__main__":
    print(json.dumps(evaluate(),indent=2,sort_keys=True))
