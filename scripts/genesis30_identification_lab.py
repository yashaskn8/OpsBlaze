"""Same-menu graph/support identification comparisons; all potential data pre-generated."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis26_graph_evidence import plan_hash
from .genesis26_graph_evidence_lab import fixture,ancestors_previous,measurement,project
from .genesis30_identifying_policy import plan_identification


def recommend(p,rows,target,objective):
    return plan_identification(plan=p,pinned_plan_hash=plan_hash(p),responses=tuple(rows),now=120,
            consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
            grounded_restoration=True,grounded_bounds=True,budget=2,reads=2,target=target,objective=objective)


def simulate(seed=26041,n=48):
    rng=random.Random(seed)
    p=fixture()
    precise=replace(p,designs=tuple(replace(d,error=0,cuts=tuple(range(12))) for d in p.designs))
    result={k:Counter() for k in ("coarse","precise")}
    for _ in range(n):
        gid=rng.randrange(len(p.graphs)); graph=p.graphs[gid]
        truth=tuple(sorted(rng.sample(p.candidates,rng.choice((0,1,1,2)))))
        nuisance=rng.randint(-1,1)
        effects={x:rng.randint(2,4) for x in truth}
        original={}; ideal={}
        for d in p.designs:
            signal=sum(effects[x] for x in set(d.restored)&set(truth)&ancestors_previous(graph,d.endpoint))
            noiseless=signal+nuisance*d.loading
            original[d.id]=measurement(p,d,noiseless+rng.randint(-d.error,d.error))
            ideal[d.id]=measurement(precise,d,noiseless,coarse=False)
        for name,m,bank in (("coarse",p,original),("precise",precise,ideal)):
            c=result[name]; c["n"]+=1
            entire=project(m,tuple(bank.values()))
            c["full_menu_support_exact"]+=entire.supports==(truth,)
            c["full_menu_graph_exact"]+=entire.compatible_graphs==(gid,)
            c["full_menu_support_truth_excluded"]+=truth not in entire.supports
            c["full_menu_graph_truth_excluded"]+=gid not in entire.compatible_graphs
            for target in ("support","graph"):
                outcome={}
                for objective in ("resolution","minimax"):
                    tag=target+"_"+objective
                    initial=[bank["pre"]]
                    d=recommend(m,initial,target,objective)
                    c[tag+"_incomplete"]+=d.status=="planning_incomplete"
                    if d.status=="model_conditional":
                        c[tag+"_guarantee_nonzero"]+=d.guaranteed_mass>0
                        c[tag+"_all_signatures_unavoidable"]+=d.unavoidable_signatures==d.signature_count
                    if d.next_read is not None:
                        design=next(x for x in m.designs if x.id==d.next_read)
                        row=bank[d.next_read]
                        initial.append(row);c[tag+"_cost"]+=design.cost
                        upper=next((x for x in design.cuts if row.lower<=x),None)
                        second=dict(d.branch_policy).get(upper)
                        if second is not None:
                            candidate=next(x for x in m.designs if x.id==second)
                            assert second!=d.next_read and design.cost+candidate.cost<=2
                            initial.append(bank[second]);c[tag+"_cost"]+=candidate.cost
                    end=project(m,tuple(initial))
                    c[tag+"_support"]+=end.supports==(truth,)
                    c[tag+"_graph"]+=end.compatible_graphs==(gid,)
                    c[tag+"_wrong_support"]+=len(end.supports)==1 and end.supports!=(truth,)
                    c[tag+"_wrong_graph"]+=len(end.compatible_graphs)==1 and end.compatible_graphs!=(gid,)
                    c[tag+"_truth_excluded"]+=truth not in end.supports or gid not in end.compatible_graphs
                    outcome[objective]=(end.supports==(truth,),end.compatible_graphs==(gid,))
                i=0 if target=="support" else 1
                c[target+"_wins"]+=outcome["resolution"][i] and not outcome["minimax"][i]
                c[target+"_losses"]+=outcome["minimax"][i] and not outcome["resolution"][i]
    return {k:dict(v) for k,v in result.items()}


if __name__=="__main__":
    print(json.dumps(simulate(),indent=2,sort_keys=True))
