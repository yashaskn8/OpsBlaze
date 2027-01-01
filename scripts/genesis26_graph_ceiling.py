"""Information sufficiency ablations: same underlying population, stronger measurement protocol."""
from collections import Counter
from dataclasses import replace
from itertools import combinations
import json
import random
from .genesis26_graph_evidence import ReadDesign
from .genesis26_graph_evidence_lab import fixture, ancestors_previous, measurement, project


def evaluate(seed=26041):
    rng=random.Random(seed)
    p=fixture()
    # New calibrated protocol has ideal integer readouts, not the old noisy coarse bins.
    exact=replace(p,designs=tuple(replace(d,error=0,cuts=tuple(range(12))) for d in p.designs))
    calibrated_ref=ReadDesign("reference",("a",),"reference","b",1,0,0,0,None,1,())
    extra=replace(exact,nodes=(*p.nodes,"reference"),designs=(*exact.designs,calibrated_ref))
    totals=Counter()
    for _ in range(96):
        graph=rng.choice(p.graphs)
        truth=tuple(sorted(rng.sample(p.candidates,rng.choice((0,1,1,2)))))
        nuisance=rng.randint(-1,1)
        effects={x:rng.randint(2,4) for x in truth}
        original={}; ideal={}
        for d in p.designs:
            restored=set(d.restored)&set(truth)&ancestors_previous(graph,d.endpoint)
            signal=sum(effects[x] for x in restored)
            noiseless=signal+nuisance*d.loading
            value=noiseless+rng.randint(-d.error,d.error)
            original[d.id]=measurement(p,d,value)
            ideal[d.id]=measurement(exact,d,noiseless,coarse=False)
        # Hindsight upper bound on actual original available readouts. Not a policy.
        candidates=[d.id for d in p.designs if d.id!="pre"]
        for tag,plan,bank,initial in (
            ("old",p,original,[original["pre"]]),
            ("precise",exact,ideal,[ideal["pre"]]),
            ("precise_reference",extra,ideal,[ideal["pre"],measurement(extra,calibrated_ref,nuisance,coarse=False)]),
        ):
            possible=any(project(plan,tuple(initial+[bank[k] for k in ks])).supports==(truth,)
                         for count in range(3) for ks in combinations(candidates,count))
            totals[tag+"_hindsight_ceiling"]+=possible
            rows=list(initial)
            for i in range(2):
                q=project(plan,tuple(rows),budget=2-i)
                if q.next_read is None: break
                rows.append(bank[q.next_read])
                totals[tag+"_additional_reads"]+=1
            result=project(plan,tuple(rows))
            totals[tag+"_correct"]+=result.supports==(truth,)
            totals[tag+"_wrong"]+=len(result.supports)==1 and result.supports!=(truth,)
            totals[tag+"_lost_truth"]+=truth not in result.supports
            totals[tag+"_graph_ambiguous"]+=result.supports==(truth,) and len(result.compatible_graphs)>1
        totals["reference_observations"]+=1
        totals["n"]+=1
    return dict(totals)

if __name__=="__main__":
    print(json.dumps(evaluate(),indent=2,sort_keys=True))
