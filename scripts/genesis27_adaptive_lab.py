"""Matched conditional planning comparisons under identical pre-collected readings."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis26_graph_evidence import Plan, ReadDesign, plan_hash
from .genesis26_graph_evidence_lab import fixture, measurement, ancestors_previous, project
from .genesis27_adaptive_evidence import plan_adaptive_evidence


def recommend(p,rows,reads,budget):
    return plan_adaptive_evidence(plan=p,pinned_plan_hash=plan_hash(p),responses=tuple(rows),now=120,
            consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
            grounded_restoration=True,grounded_bounds=True,budget=budget,reads=reads)


def compare(p,truth,bank,initial,counts):
    begin={k:recommend(p,initial,read,2) for k,read in (("greedy",1),("adaptive",2))}
    if all(v.status=="model_conditional" for v in begin.values()):
        counts["first_diff"]+=begin["greedy"].next_read!=begin["adaptive"].next_read
        counts["adaptive_first_better_mean"]+=begin["adaptive"].mean_supports<begin["greedy"].mean_supports
    results={}
    for method in ("greedy","adaptive"):
        rows=list(initial)
        money=2
        for depth in range(2):
            q=begin[method] if depth==0 else recommend(p,rows,1,money)
            if q.next_read is None:
                break
            d=next(x for x in p.designs if x.id==q.next_read)
            if d.cost>money or any(r.read_id==d.id for r in rows):
                raise AssertionError("budget or reused read")
            rows.append(bank[d.id])
            counts[method+"_reads"]+=1
            counts[method+"_cost"]+=d.cost
            money-=d.cost
        end=project(p,tuple(rows))
        exact=end.supports==(truth,)
        counts[method+"_correct"]+=exact
        counts[method+"_wrong_unique"]+=len(end.supports)==1 and not exact
        counts[method+"_truth_excluded"]+=truth not in end.supports
        counts[method+"_remaining"]+=len(end.supports)
        results[method]=exact
    counts["wins"]+=results["adaptive"] and not results["greedy"]
    counts["losses"]+=results["greedy"] and not results["adaptive"]
    counts["n"]+=1


def replay(seed=26041):
    rng=random.Random(seed)
    p=fixture()
    precise=replace(p,designs=tuple(replace(d,error=0,cuts=tuple(range(12))) for d in p.designs))
    result={k:Counter() for k in ("coarse","precise")}
    for _ in range(96):
        graph=rng.choice(p.graphs)
        truth=tuple(sorted(rng.sample(p.candidates,rng.choice((0,1,1,2)))))
        nuisance=rng.randint(-1,1)
        effects={x:rng.randint(2,4) for x in truth}
        original={}; ideal={}
        for d in p.designs:
            signal=sum(effects[x] for x in set(d.restored)&set(truth)&ancestors_previous(graph,d.endpoint))
            noiseless=signal+nuisance*d.loading
            original[d.id]=measurement(p,d,noiseless+rng.randint(-d.error,d.error))
            ideal[d.id]=measurement(precise,d,noiseless,coarse=False)
        for k,plan,bank in (("coarse",p,original),("precise",precise,ideal)):
            compare(plan,truth,bank,[bank["pre"]],result[k])
    return {k:dict(v) for k,v in result.items()}


def varied(seed=27033):
    rng=random.Random(seed)
    counts=Counter()
    names=("a","b","c","d")
    nodes=(*names,"y","z")
    for _ in range(96):
        graphs=[]
        while len(graphs)<3:
            g=tuple((u,v) for i,u in enumerate(nodes) for v in nodes[i+1:] if rng.random()<.35)
            if g not in graphs:
                graphs.append(g)
        menus=[]
        for j in range(8):
            s=tuple(sorted(rng.sample(names,rng.randint(1,4))))
            mode=rng.choice((0,1,1,-1))
            menus.append(ReadDesign(str(j),s,rng.choice(nodes),"b",rng.randint(-1,1),rng.choice((0,0,1)),
                          mode,0 if mode==0 else 2,3,rng.choice((1,1,2)),(-2,0,1,2,3,4)))
        p=Plan("t","experiment","epoch","challenge","paired-ticks",nodes,tuple(graphs),names,2,(("b",100,110),),
               rng.randint(0,1),tuple(menus),150,50)
        graph=rng.choice(graphs)
        truth=tuple(sorted(rng.sample(names,rng.choice((0,1,1,2)))))
        disturbance=rng.randint(-p.nuisance_bound,p.nuisance_bound)
        bank={}
        for d in p.designs:
            active=bool(set(truth)&set(d.restored)&ancestors_previous(graph,d.endpoint))
            signal=0 if not active else rng.randint(-3,3) if d.direction==0 else d.direction*rng.randint(2,3)
            value=signal+disturbance*d.loading+rng.randint(-d.error,d.error)
            bank[d.id]=measurement(p,d,value)
        compare(p,truth,bank,[bank["0"]],counts)
    return dict(counts)


if __name__=="__main__":
    print(json.dumps(dict(replay=replay(),varied=varied()),indent=2,sort_keys=True))
