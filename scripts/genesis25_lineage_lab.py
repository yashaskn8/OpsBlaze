"""Controlled group-alias, hidden common-mode and calibration-offset experiments."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis25_lineage import Lineage, Node, Observation, Target, lineage_hash, project_lineage


def fixture(group_sizes=(3,1,1),faults=1,bias=0,blind=0):
    groups=tuple(tuple(f"group-{i}-observer-{j}" for j in range(n)) for i,n in enumerate(group_sizes))
    observers=tuple(x for group in groups for x in group)
    graph=tuple(Node(f"root-{i}",()) for i in range(len(groups)))+tuple(
        Node(o,(f"root-{i}",)) for i,group in enumerate(groups) for o in group)
    plan=Lineage("t","experiment","e","nonce","same-physical-residual",("x","y"),
                 (("a",10,11),("b",20,21)),observers,graph,faults,bias,blind,6,3,40,30)
    return plan,groups


def flat_graph(plan):
    roots=tuple("flat-"+o for o in plan.observers)
    return replace(plan,graph=tuple(Node(r,()) for r in roots)+tuple(Node(o,(r,)) for o,r in zip(plan.observers,roots,strict=True)))


def panel(plan,diffs,bands):
    scope=plan.tenant,plan.experiment,plan.epoch,plan.challenge
    targets=tuple(Target(scope,s,b,plan.basis,"target:"+s+":"+b,end,*diffs[s,b])
                  for s in plan.sites for b,_,end in plan.blocks)
    observations=tuple(Observation(scope,o,s,b,plan.basis,o+":"+s+":"+b,end,*bands[o,s,b])
                  for o in plan.observers for s in plan.sites for b,_,end in plan.blocks)
    return observations,targets


def run(plan,records,**overrides):
    return project_lineage(**dict(dict(lineage=plan,pinned_lineage_hash=lineage_hash(plan),
                   observations=records[0],targets=records[1],now=25,consumed=frozenset(),
                   authenticated_inputs=True,grounded_provenance=True,grounded_bias=True),**overrides))


def evaluate(seed=25001):
    rng=random.Random(seed)
    results={}
    for scenario in ("duplicate_majority_disjoint","duplicate_majority_overlap","two_groups_collude","correlated_calibration"):
        counts=Counter()
        p,groups=fixture(bias=2 if scenario=="correlated_calibration" else 0)
        for i in range(48):
            sign=rng.choice((-1,1))
            effects={"x":3*sign,"y":0}
            if scenario=="correlated_calibration":
                b0=rng.choice((1,2))
                effects={"x":sign*(3+b0),"y":sign*(2+b0)}
            truth=tuple(s for s in p.sites if effects[s])
            diffs={}; bands={}
            for b,_,_ in p.blocks:
                for s in p.sites:
                    if scenario=="correlated_calibration":
                        delta=-sign*b0
                        v=effects[s]+delta
                    else:
                        delta=0
                        v=effects[s]+delta
                    diffs[s,b]=(v,v)
                    for j,group in enumerate(groups):
                        for o in group:
                            if scenario=="correlated_calibration":
                                obs=(0,0)
                            elif scenario=="duplicate_majority_overlap":
                                obs=(v,v) if j==0 else (min(0,v),max(0,v))
                            elif scenario=="two_groups_collude":
                                obs=(v,v) if j<2 else (0,0)
                            else:
                                obs=(v,v) if j==0 else (0,0)
                            bands[o,s,b]=obs
            records=panel(p,diffs,bands)
            for label,q in (("graph",run(p,records)),("flat",run(flat_graph(p),records)),
                            ("marginal",run(p,records,exact=False))):
                complete=q.status=="model_conditional_complete"
                supported=q.status.startswith("model_conditional")
                counts[label+"_correct"]+=complete and q.forced==truth
                counts[label+"_wrong"]+=complete and q.forced!=truth
                counts[label+"_truth_excluded"]+=supported and not set(q.forced)<=set(truth)<=set(q.possible)
                counts[label+"_partial"]+=q.status=="model_conditional_partial"
                counts[label+"_unsupported"]+=not supported
                counts[label+"_causal_certified"]+=q.causal_certified
            counts["n"]+=1
        results[scenario]=dict(counts)
    return results


if __name__=="__main__":
    print(json.dumps(evaluate(),sort_keys=True,indent=2))
