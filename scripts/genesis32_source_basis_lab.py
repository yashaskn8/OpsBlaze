"""Disclosed synthetic source-basis lab; all potential measurements pre-generated."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis26_graph_evidence import Response
from .genesis26_graph_evidence_lab import fixture
from .genesis32_source_basis import BasisPlan, BasisProbe, basis_hash, evaluate_basis


def profile(precise=False):
    restoration = fixture()
    if precise:
        restoration = replace(restoration, designs=tuple(replace(d,error=0,cuts=tuple(range(12)))
                                                          for d in restoration.designs))
    # Predefined source menu from graph nodes, never selected from hidden model.
    # Known signed excitation and a paired scalar read are both physically
    # admitted only in this synthetic lab. Reads include the full restoration.
    cuts = tuple(range(-10, 24, 1 if precise else 2))
    probes = tuple(BasisProbe(f"s-{x}-{y}", x, sign*8, y, "b", loading,
                              0 if precise else 1, 1, cuts)
                   for x,y,sign,loading in (("a","u",1,1),("b","u",-1,-1),
                                            ("c","u",1,-1),("d","v",-1,1),
                                            ("u","v",1,1),("v","u",-1,-1)))
    return BasisPlan(restoration, (1,), (2,3,4), probes)


def evaluate(p, rows, target, menu, reads=2, budget=2):
    return evaluate_basis(plan=p,pinned_hash=basis_hash(p),responses=tuple(rows),now=120,
                    consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
                    grounded_restoration=True,grounded_bounds=True,grounded_persistence=True,
                    grounded_source_contrast=True,budget=budget,reads=reads,target=target,menu=menu)


def calc(graph, inputs, endpoint):
    # Independent repeated path-level propagation; this lab uses unit-gain DAGs.
    current = dict(inputs)
    total = current.get(endpoint,0)
    while current:
        following = {}
        for a,b in graph:
            if a in current:
                following[b] = following.get(b,0) + current[a]
        total += following.get(endpoint,0)
        current = following
    return total


def measure(counts,plan,graph,support,tag,rows):
    q = evaluate(plan,rows,"joint","combined",0,0)
    counts[tag+"_graph"] += q.graph_ids==(graph,)
    counts[tag+"_support"] += q.supports==(support,)
    counts[tag+"_joint"] += q.pairs==((graph,support),)
    counts[tag+"_truth_excluded"] += (graph,support) not in q.pairs
    counts[tag+"_certified"] += q.causal_certified


def simulate(seed=32063, n=24):
    results = {}
    for precise in (False,True):
        rng = random.Random(seed)
        p = profile(precise)
        m = p.restoration
        designs = {d.id:d for d in (*m.designs,*p.probes)}
        c = Counter()
        for _ in range(n):
            graph = rng.randrange(len(m.graphs))
            support = tuple(sorted(rng.sample(m.candidates,rng.choice((0,1,1,2)))))
            shifts = {x:rng.choice(p.strengths) for x in support}
            nuisance = rng.randint(-1,1)
            bank = {}
            for d in designs.values():
                inputs = ({x:a for x,a in shifts.items() if x in d.restored}
                          if not isinstance(d,BasisProbe) else dict(shifts))
                if isinstance(d,BasisProbe):
                    inputs[d.source] = inputs.get(d.source,0)+d.amplitude
                value = calc(m.graphs[graph], inputs, d.endpoint)+d.loading*nuisance+rng.randint(-d.error,d.error)
                lo = hi = value
                if not precise:
                    lo = max((k+1 for k in d.cuts if k<value),default=-100)
                    hi = min((k for k in d.cuts if value<=k),default=100)
                bank[d.id] = Response((m.tenant,m.experiment,m.epoch,m.challenge),m.basis,
                                       d.id,"receipt-"+d.id,105,lo,hi)
            measure(c,p,graph,support,"pre",[bank["pre"]])
            for target in ("graph","joint"):
                for menu,greedy in (("restoration",False),("combined",False),("combined",True)):
                    tag = target+"_"+menu+("_greedy" if greedy else "")
                    rows = [bank["pre"]]
                    budget = 2
                    rec = evaluate(p,rows,target,menu,1 if greedy else 2,budget)
                    first = rec.next_read
                    c[tag+"_incomplete"] += rec.status=="planning_incomplete"
                    if first is not None:
                        row = bank[first]
                        rows.append(row)
                        budget -= designs[first].cost
                        c[tag+"_reads"] += 1
                        c[tag+"_source_excitations"] += isinstance(designs[first],BasisProbe)
                        if greedy:
                            nxt = evaluate(p,rows,target,menu,1,budget)
                            c[tag+"_incomplete"] += nxt.status=="planning_incomplete"
                            second = nxt.next_read
                        else:
                            bound = next((k for k in designs[first].cuts if row.lower<=k),None)
                            second = dict(rec.branch_policy).get(bound)
                        if second is not None:
                            assert second!=first and designs[second].cost<=budget
                            rows.append(bank[second])
                            c[tag+"_reads"] += 1
                            c[tag+"_source_excitations"] += isinstance(designs[second],BasisProbe)
                    measure(c,p,graph,support,tag,rows)
            c["n"] += 1
        results["precise" if precise else "coarse"] = dict(c)
    return results


if __name__ == "__main__":
    print(json.dumps(simulate(),indent=2,sort_keys=True))
