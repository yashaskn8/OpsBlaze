"""Disclosed matched full-basis, exact finite comparator, and sham controls."""
from collections import Counter
from dataclasses import replace
from itertools import combinations
import json
import random
from time import perf_counter

from .genesis33_transfer_matrix import TransferPlan,TransferObservation,evaluate_transfer,transfer_hash


def plan(coded=False):
    nodes=("a","b","c","d")
    edges=tuple(combinations(nodes,2))
    graphs=tuple(tuple(edges[i] for i in range(len(edges)) if mask>>i&1) for mask in range(1<<len(edges)))
    columns=((4,0,0,0),(0,4,0,0),(0,0,4,0),(0,0,0,4)) if not coded else (
              (2,2,2,2),(2,-2,2,-2),(2,2,-2,-2),(2,-2,-2,2))
    return TransferPlan(("tenant","experiment","epoch","challenge"),"independent-transfer",nodes,graphs,
                        (-2,-1,1,2),columns,((100,110),(111,120),(121,130),(131,140)),160,60)


def response(p,g,weights,u):
    # Independent path-based simulator: each edge transmits upstream increments.
    index={v:i for i,v in enumerate(p.nodes)}
    v=list(u);current=list(u)
    for _ in range(len(p.nodes)-1):
        next_v=[0]*len(v)
        for (a,b),w in zip(g,weights,strict=True):
            next_v[index[b]]+=w*current[index[a]]
        v=[x+y for x,y in zip(v,next_v,strict=True)]
        current=next_v
    return tuple(v)


def evaluate(p,rows,method="prune",**kw):
    args=dict(plan=p,pinned_hash=transfer_hash(p),observations=tuple(rows),now=145,
               consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
               grounded_mechanisms=True,grounded_bounds=True,grounded_input_measurement=True,method=method)
    args.update(kw)
    return evaluate_transfer(**args)


def rows(p,g,weights,error,jitter):
    data=[]
    for i,u in enumerate(p.stimuli):
        expected=response(p,g,weights,u)
        outputs=tuple((y+offset-error,y+offset+error) for y,offset in zip(expected,jitter[i],strict=True))
        data.append(TransferObservation(p.scope,p.basis,i,"receipt-"+str(i),p.windows[i][0],tuple((x,x) for x in u),outputs))
    return tuple(data)


def run(seed=33041,n=12):
    result={}
    for error in (0,1,2):
        for coded in (False,True):
            p=plan(coded);rng=random.Random(seed+error);c=Counter()
            c["n"]=n;c["per_panel_input_reads"]=len(p.nodes)**2;c["per_panel_output_contrasts"]=len(p.nodes)**2
            c["per_panel_scalar_output_samples"]=2*len(p.nodes)**2
            c["squared_excitation_energy"]=sum(x*x for column in p.stimuli for x in column)
            c["nonzero_source_entries"]=sum(x!=0 for column in p.stimuli for x in column)
            for _ in range(n):
                g=rng.randrange(len(p.graphs));weights=tuple(rng.choice(p.gains) for _ in p.graphs[g])
                jitter=tuple(tuple(rng.randint(-error,error) for _ in p.nodes) for _ in p.stimuli)
                observed=rows(p,p.graphs[g],weights,error,jitter)
                methods={}
                for name in ("prune","exhaustive"):
                    start=perf_counter()
                    q=evaluate(p,observed,name)
                    c[name+"_runtime_ns"]+=int((perf_counter()-start)*1e9)
                    c[name+"_assignments_examined"]+=q.assignments_examined
                    c[name+"_unique_graph"]+=q.graph_ids==(g,)
                    c[name+"_unique_assignment"]+=q.assignments==((g,weights),)
                    c[name+"_truth_excluded"]+=(g,weights) not in q.assignments
                    c[name+"_certified"]+=q.causal_certified
                    methods[name]=q.assignments
                c["exact_projection_agreement"]+=methods["prune"]==methods["exhaustive"]
                # Missing actuator excitation, accurately observed as all-zero
                # and then deliberately lied about in a separate wrong-contract arm.
                if error==0:
                    sham=tuple(replace(o,inputs=tuple((0,0) for _ in p.nodes),outputs=tuple((0,0) for _ in p.nodes)) for o in observed)
                    c["sham_honest_withheld"]+=evaluate(p,sham).status=="delivered_source_input_disagrees"
                    lie=tuple(replace(o,outputs=tuple((0,0) for _ in p.nodes)) for o in observed)
                    c["sham_false_monitor_contradicted"]+=evaluate(p,lie).status=="transfer_model_contradicted"
            result[("coded" if coded else "one_hot")+"_error_"+str(error)]=dict(c)
    return result

if __name__=="__main__":
    print(json.dumps(run(),indent=2,sort_keys=True))
