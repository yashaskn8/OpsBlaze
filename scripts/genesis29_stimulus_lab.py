"""Known synthetic stimuli are predefined independently of hidden graphs and active supports."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis28_regime_support import Channel,Readout
from .genesis28_regime_lab import fixture, simulate, run as restoration_run
from .genesis29_stimulus_support import Stimulus,CalibratedPlan,calibrated_hash,project_stimuli


def build(signed,noisy):
    base=fixture(signed,noisy,False)
    # Direct shortcuts can share reachability with a chain. Individual
    # stimulus fits may vary gains; a single invariant transfer model cannot.
    graphs=((("a","m"),("m","y"),("b","y")),
            (("a","m"),("m","y"),("b","y"),("a","y")),
            (("a","y"),("b","m"),("m","y")),
            (("a","y"),("b","m"),("m","y"),("b","y")))
    model=replace(base,graphs=graphs)
    stimuli=tuple(Stimulus("stim-"+v,((v,1),),140+10*i,145+10*i,int(noisy),
                  tuple(Channel(node,int(noisy),1) for node in model.nodes))
                  for i,v in enumerate(("a","b","m")))
    return CalibratedPlan(model,stimuli)


def stimulus_data(plan,gid,gains,rng):
    m=plan.restoration; graph=m.graphs[gid]
    rows=[]
    for r in plan.stimuli:
        inputs=dict(r.inputs); common=rng.randint(-r.nuisance_bound,r.nuisance_bound)
        cache={}
        def response(v,inputs=inputs,cache=cache):
            if v not in cache:
                cache[v]=inputs.get(v,0)+sum(gains[i]*response(u) for i,(u,z) in enumerate(graph) if z==v)
            return cache[v]
        for c in r.channels:
            y=response(c.node)+common*c.loading+rng.randint(-c.error,c.error)
            rows.append(Readout((m.tenant,m.experiment,m.epoch,m.challenge),m.basis,r.id,c.node,
                          "stimulus-row-"+r.id+"-"+c.node,r.end,y,y))
    return tuple(rows)


def run(p,rows,**overrides):
    return project_stimuli(**dict(dict(plan=p,pinned_plan_hash=calibrated_hash(p),readouts=rows,now=180,
             consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
             grounded_mechanisms=True,grounded_grids=True,grounded_stimuli=True),**overrides))


def evaluate(seed=29013):
    result={}
    for name,signed,noisy in (("unsigned_ideal",False,False),("signed_ideal",True,False),("signed_noisy",True,True)):
        latent=random.Random(seed); old_rng=random.Random(seed+1); calibration_rng=random.Random(seed+2)
        p=build(signed,noisy); m=p.restoration
        totals=Counter()
        for _ in range(32):
            gid=latent.randrange(len(m.graphs)); gains=tuple(latent.choice(m.gains) for _ in m.graphs[gid])
            truth=tuple(sorted(latent.sample(m.candidates,latent.choice((0,1,1,2)))))
            shifts={s:latent.choice(m.strengths) for s in truth}
            baseline=simulate(m,gid,gains,shifts,old_rng)
            extra=stimulus_data(p,gid,gains,calibration_rng)
            old=restoration_run(m,baseline)
            candidate=run(p,(*baseline,*extra))
            for tag,supports,graphs in (("restore_only",old.supports,old.graph_ids),
                      ("same_info_refit",candidate.independent_regime_supports,candidate.independent_graph_ids),
                      ("joint",candidate.supports,candidate.graph_ids)):
                exact=supports==(truth,)
                totals[tag+"_support_exact"]+=exact
                totals[tag+"_wrong_support"]+=len(supports)==1 and not exact
                totals[tag+"_support_truth_excluded"]+=truth not in supports
                totals[tag+"_graph_exact"]+=graphs==(gid,)
                totals[tag+"_wrong_graph"]+=len(graphs)==1 and graphs!=(gid,)
                totals[tag+"_graph_truth_excluded"]+=gid not in graphs
                totals[tag+"_support_exact_graph_ambiguous"]+=exact and len(graphs)>1
            totals["restoration_readouts"]+=len(baseline)
            totals["extra_calibration_readouts"]+=len(extra)
            totals["n"]+=1
            assert not candidate.causal_certified
        result[name]=dict(totals)
    return result


if __name__=="__main__":
    print(json.dumps(evaluate(),sort_keys=True,indent=2))
