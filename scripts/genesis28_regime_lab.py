"""Matched multi-regime simulation; paired graphs and coefficients shared by construction."""
from collections import Counter
import json
import random

from .genesis28_regime_support import Channel, Regime, Model, Readout, model_hash, project_regimes


def fixture(signed=True,noisy=False,mediator=False):
    nodes=("a","b","m","y"); candidates=("a","b","y")
    graphs=((("a","y"),("b","y")),
            (("a","m"),("m","y"),("b","y")),
            (("a","y"),("b","m"),("m","y")),
            (("a","m"),("b","m"),("m","y")))
    groups=(("a","b"),("a","y"),("b","y"))
    if mediator:
        groups=(*groups,("a","b","y"))
    regimes=tuple(Regime(str(i),s,100+10*i,105+10*i,int(noisy),
        (Channel("y",int(noisy),1),Channel("m",int(noisy),1)) if mediator else (Channel("y",int(noisy),1),))
        for i,s in enumerate(groups))
    values=(-1,1,2) if signed else (1,2)
    strengths=(-2,-1,1,2) if signed else (1,2)
    return Model("lab","paired","epoch","nonce","ticks",nodes,graphs,candidates,values,strengths,2,regimes,200,110)


def simulate(model,graph_index,gains,shifts,rng):
    """Independent recursive response propagation, purely controlled."""
    graph=model.graphs[graph_index]
    rows=[]
    for r in model.regimes:
        disturbance=rng.randint(-r.nuisance_bound,r.nuisance_bound)
        cache={}
        def value(v,graph=graph,regime=r,cache=cache):
            if v not in cache:
                cache[v]=(shifts.get(v,0) if v in regime.restored else 0)+sum(
                     gains[i]*value(u) for i,(u,w) in enumerate(graph) if v==w)
            return cache[v]
        for c in r.channels:
            measured=value(c.node)+c.loading*disturbance+rng.randint(-c.error,c.error)
            rows.append(Readout((model.tenant,model.experiment,model.epoch,model.challenge),model.basis,
                   r.id,c.node,"row-"+r.id+"-"+c.node,r.end,measured,measured))
    return tuple(rows)


def run(model,rows,**kw):
    return project_regimes(**dict(dict(model=model,pinned_model_hash=model_hash(model),readouts=rows,now=150,
            consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
            grounded_mechanisms=True,grounded_grids=True),**kw))


def evaluate(seed=28031):
    output={}
    for scenario,signed,noisy,mediator in (("unsigned_exact",False,False,False),("signed_exact",True,False,False),
                        ("signed_noisy",True,True,False),("signed_noisy_mediator",True,True,True)):
        # Match signed/noisy latent draws across observed-channel protocols:
        # separate parameter RNG from measurement nuisance/noise RNG.
        latent=random.Random(seed)
        measurements=random.Random(seed+1)
        m=fixture(signed,noisy,mediator)
        counts=Counter()
        for _ in range(48):
            gid=latent.randrange(len(m.graphs))
            gains=tuple(latent.choice(m.gains) for _ in m.graphs[gid])
            truth=tuple(sorted(latent.sample(m.candidates,latent.choice((0,1,1,2)))))
            shifts={s:latent.choice(m.strengths) for s in truth}
            rows=simulate(m,gid,gains,shifts,measurements)
            q=run(m,rows)
            assert not q.causal_certified
            for tag,labels,graphs in (("joint",q.supports,q.graph_ids),("refit",q.independent_regime_supports,q.independent_graph_ids)):
                exact=labels==(truth,)
                counts[tag+"_support_exact"]+=exact
                counts[tag+"_wrong_support"]+=len(labels)==1 and not exact
                counts[tag+"_truth_support_excluded"]+=truth not in labels
                counts[tag+"_graph_exact"]+=graphs==(gid,)
                counts[tag+"_wrong_graph"]+=len(graphs)==1 and graphs!=(gid,)
                counts[tag+"_truth_graph_excluded"]+=gid not in graphs
                counts[tag+"_support_exact_graph_ambiguous"]+=exact and len(graphs)>1
                counts[tag+"_candidate_supports"]+=len(labels)
            counts["assignments_examined"]+=q.assignments_examined
            counts["readouts"]+=len(rows)
            counts["n"]+=1
        output[scenario]=dict(counts)
    return output


if __name__=="__main__":
    print(json.dumps(evaluate(),sort_keys=True,indent=2))
