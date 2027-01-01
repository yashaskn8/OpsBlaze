"""Out-of-contract sham excitation red team; never count as model-valid accuracy."""
from collections import Counter
import json
import random

from .genesis26_graph_evidence import Response
from .genesis32_source_basis import BasisProbe,basis_hash,evaluate_basis
from .genesis32_source_basis_lab import calc,evaluate,profile


def simulate(seed=32944,n=24):
    rng=random.Random(seed)
    p=profile(False)
    m=p.restoration
    designs={d.id:d for d in (*m.designs,*p.probes)}
    c=Counter()
    for _ in range(n):
        g=rng.randrange(len(m.graphs))
        s=tuple(sorted(rng.sample(m.candidates,rng.choice((0,1,1,2)))))
        shifts={x:rng.choice(p.strengths) for x in s}
        nuisance=rng.randint(-1,1)
        bank={}
        for d in designs.values():
            # Actual excitation deliberately DOES NOT happen. A false external
            # contract claims that it did. This is an out-of-model adversary.
            inputs=({x:a for x,a in shifts.items() if x in d.restored}
                    if not isinstance(d,BasisProbe) else dict(shifts))
            value=calc(m.graphs[g],inputs,d.endpoint)+d.loading*nuisance+rng.randint(-d.error,d.error)
            lo=max((x+1 for x in d.cuts if x<value),default=-100)
            hi=min((x for x in d.cuts if value<=x),default=100)
            bank[d.id]=Response((m.tenant,m.experiment,m.epoch,m.challenge),m.basis,d.id,"r-"+d.id,105,lo,hi)
        rows=[bank["pre"]]
        q=evaluate(p,rows,"graph","combined")
        if q.next_read:
            key=q.next_read
            first=bank[key];rows.append(first)
            k=next((x for x in designs[key].cuts if first.lower<=x),None)
            second=dict(q.branch_policy).get(k)
            # An impossible bin has no qualified continuation.
            if second:
                rows.append(bank[second])
        bad=evaluate(p,rows,"graph","combined",0,0)
        unknown=evaluate_basis(plan=p,pinned_hash=basis_hash(p),responses=tuple(rows),now=120,
              consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
              grounded_restoration=True,grounded_bounds=True,grounded_persistence=True,
              grounded_source_contrast=False)
        c["unqualified_withheld"] += unknown.status=="unsupported_external_basis_contract"
        c["false_attested_model_contradicted"] += bad.status=="basis_model_contradicted"
        c["false_attested_wrong_singleton_graph"] += len(bad.graph_ids)==1 and bad.graph_ids!=(g,)
        c["false_attested_truth_excluded"] += bool(bad.pairs) and (g,s) not in bad.pairs
        c["false_attested_causal_certified"] += bad.causal_certified
        c["unqualified_causal_certified"] += unknown.causal_certified
        c["n"]+=1
    return dict(c)

if __name__=="__main__":
    print(json.dumps(simulate(),indent=2,sort_keys=True))
