"""Same measured readouts under broad vs externally known narrower generator law."""
from collections import Counter
from dataclasses import replace
import json
import random
from .genesis26_graph_evidence import plan_hash
from .genesis26_graph_evidence_lab import fixture,measurement,ancestors_previous,project
from .genesis30_identifying_policy import plan_identification
from .genesis31_persistent_evidence import PersistentContract,contract_hash,persistent_evidence


def run(p,rows,**kw):
    contract=PersistentContract(plan_hash(p),(1,),(2,3,4))
    return persistent_evidence(**dict(dict(plan=p,pinned_plan_hash=plan_hash(p),contract=contract,
           pinned_contract_hash=contract_hash(contract),responses=tuple(rows),now=120,
           consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
           grounded_restoration=True,grounded_bounds=True,grounded_persistence=True),**kw))


def broad_plan(p,rows,target,reads,budget):
    return plan_identification(plan=p,pinned_plan_hash=plan_hash(p),responses=tuple(rows),now=120,
          consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
          grounded_restoration=True,grounded_bounds=True,target=target,objective="minimax",reads=reads,budget=budget)


def compare(seed=26041,n=48):
    rng=random.Random(seed);p=fixture()
    exact=replace(p,designs=tuple(replace(d,error=0,cuts=tuple(range(12))) for d in p.designs))
    counts={tag:Counter() for tag in ("coarse","precise")}
    for _ in range(n):
        gid=rng.randrange(len(p.graphs)); graph=p.graphs[gid]
        truth=tuple(sorted(rng.sample(p.candidates,rng.choice((0,1,1,2)))))
        nuisance=rng.randint(-1,1); effects={x:rng.randint(2,4) for x in truth}
        original={};ideal={}
        for d in p.designs:
            # Original published synthetic generator: unique paths and unit
            # transfer; the same persistent effect contributes to all readouts.
            value=sum(effects[x] for x in set(d.restored)&set(truth)&ancestors_previous(graph,d.endpoint))+nuisance*d.loading
            original[d.id]=measurement(p,d,value+rng.randint(-d.error,d.error))
            ideal[d.id]=measurement(exact,d,value,coarse=False)
        for name,plan,bank in (("coarse",p,original),("precise",exact,ideal)):
            c=counts[name];c["n"]+=1
            for phase,rows in (("initial",(bank["pre"],)),("all",tuple(bank.values()))):
                broad=project(plan,rows);narrow=run(plan,rows)
                for tag,supports,graphs in (("broad",broad.supports,broad.compatible_graphs),
                                           ("persistent",narrow.supports,narrow.graph_ids)):
                    k=tag+"_"+phase
                    c[k+"_support"]+=supports==(truth,)
                    c[k+"_graph"]+=graphs==(gid,)
                    c[k+"_lost"]+=truth not in supports or gid not in graphs
                assert set(narrow.supports)<=set(broad.supports)
                assert set(narrow.graph_ids)<=set(broad.compatible_graphs)
            for target in ("support","graph"):
                outcomes={}
                for arm in ("broad","persistent"):
                    tag=arm+"_"+target
                    rows=[bank["pre"]]
                    q=broad_plan(plan,rows,target,2,2) if arm=="broad" else run(plan,rows,target=target,reads=2,budget=2)
                    c[tag+"_incomplete"]+=q.status=="planning_incomplete"
                    if q.next_read is not None:
                        d=next(x for x in plan.designs if x.id==q.next_read)
                        row=bank[d.id];rows.append(row);c[tag+"_cost"]+=d.cost
                        upper=next((a for a in d.cuts if row.lower<=a),None)
                        second=dict(q.branch_policy).get(upper)
                        if second is not None:
                            d2=next(x for x in plan.designs if x.id==second)
                            assert second!=d.id and d.cost+d2.cost<=2
                            rows.append(bank[second]);c[tag+"_cost"]+=d2.cost
                    final=project(plan,tuple(rows)) if arm=="broad" else run(plan,tuple(rows))
                    s=final.supports;g=final.compatible_graphs if arm=="broad" else final.graph_ids
                    c[tag+"_support"]+=s==(truth,)
                    c[tag+"_graph"]+=g==(gid,)
                    c[tag+"_wrong_support"]+=len(s)==1 and s!=(truth,)
                    c[tag+"_wrong_graph"]+=len(g)==1 and g!=(gid,)
                    c[tag+"_lost"]+=truth not in s or gid not in g
                    outcomes[arm]=(s==(truth,),g==(gid,))
                i=0 if target=="support" else 1
                c[target+"_wins"]+=outcomes["persistent"][i] and not outcomes["broad"][i]
                c[target+"_losses"]+=outcomes["broad"][i] and not outcomes["persistent"][i]
    return {k:dict(v) for k,v in counts.items()}


if __name__=="__main__":
    print(json.dumps(compare(),sort_keys=True,indent=2))
