"""Controlled paired-response panels with supplied graph uncertainty and fixed read budgets."""
from collections import Counter
import json
import random

from .genesis26_graph_evidence import Plan, ReadDesign, Response, plan_hash, project_graph_evidence


def fixture(nuisance=1):
    candidates=("a","b","c","d")
    graphs=(
        (("a","u"),("b","u"),("c","v"),("d","v"),("u","v")),
        (("a","u"),("b","v"),("c","u"),("d","v"),("u","v")),
        (("a","v"),("b","u"),("c","v"),("d","u"),("v","u")),
    )
    menu=(
        ReadDesign("pre",candidates,"v","b",1,1,1,2,12,1,(0,2,4,6,8)),
        ReadDesign("ab",("a","b"),"u","b",1,1,1,2,8,1,(0,2,4,6)),
        ReadDesign("cd",("c","d"),"v","b",1,1,1,2,8,1,(0,2,4,6)),
        ReadDesign("ac",("a","c"),"v","b",-1,1,1,2,8,1,(0,2,4,6)),
        ReadDesign("bd",("b","d"),"u","b",-1,1,1,2,8,1,(0,2,4,6)),
        ReadDesign("a",("a",),"a","b",1,1,1,2,4,1,(0,1,2,3,4)),
        ReadDesign("b",("b",),"b","b",-1,1,1,2,4,1,(0,1,2,3,4)),
        ReadDesign("c",("c",),"c","b",1,1,1,2,4,1,(0,1,2,3,4)),
        ReadDesign("d",("d",),"d","b",-1,1,1,2,4,1,(0,1,2,3,4)),
    )
    return Plan("t","experiment","epoch","challenge","paired-ticks",(*candidates,"u","v"),graphs,candidates,2,
                (("b",100,110),),nuisance,menu,150,50)


def ancestors_previous(graph,endpoint):
    # Independent transitive reachability by fixed-point set expansion.
    result={endpoint}
    while True:
        next_set=result|{a for a,b in graph if b in result}
        if next_set==result:
            return result
        result=next_set


def project(p,responses,**overrides):
    return project_graph_evidence(**dict(dict(plan=p,pinned_plan_hash=plan_hash(p),responses=responses,now=120,
            consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
            grounded_restoration=True,grounded_bounds=True),**overrides))


def measurement(p,design,value,coarse=True):
    if coarse:
        lo=max((c+1 for c in design.cuts if c<value),default=-100)
        hi=min((c for c in design.cuts if c>=value),default=100)
    else:
        lo=hi=value
    return Response((p.tenant,p.experiment,p.epoch,p.challenge),p.basis,design.id,"r-"+design.id,105,lo,hi)


def evaluate(seed=26041):
    rng=random.Random(seed)
    p=fixture()
    totals=Counter()
    for trial in range(96):
        graph=rng.choice(p.graphs)
        support=tuple(sorted(rng.sample(p.candidates,rng.choice((0,1,1,2)))))
        nuisance=rng.randint(-1,1)
        effects={x:rng.randint(2,4) for x in support}
        readings={}
        for d in p.designs:
            restored=set(d.restored)&set(support)&ancestors_previous(graph,d.endpoint)
            signal=sum(effects[x] for x in restored)
            # All hypothetical physical readings drawn BEFORE any recommendation.
            value=signal+nuisance*d.loading+rng.randint(-d.error,d.error)
            readings[d.id]=measurement(p,d,value)
        outcomes={"passive":project(p,()),"one":project(p,(readings["pre"],))}
        for tag in ("fixed","designed"):
            rows=[readings["pre"]]
            spent=0
            for i in range(2):
                if tag=="designed":
                    q=project(p,tuple(rows),budget=2-spent)
                    key=q.next_read
                else:
                    key=("ab","cd")[i]
                if key is None: break
                rows.append(readings[key])
                spent+=1
            outcomes[tag]=project(p,tuple(rows))
            totals[tag+"_additional_reads"]+=spent
        for tag,q in outcomes.items():
            totals[tag+"_correct"]+=q.supports==(support,)
            totals[tag+"_wrong_unique"]+=len(q.supports)==1 and q.supports!=(support,)
            totals[tag+"_lost_truth"]+=support not in q.supports
            totals[tag+"_correct_graph_ambiguous"]+=q.supports==(support,) and len(q.compatible_graphs)>1
            totals[tag+"_abstentions"]+=len(q.supports)!=1
        totals["n"]+=1
    return dict(totals)


if __name__=="__main__":
    print(json.dumps(evaluate(),indent=2,sort_keys=True))
