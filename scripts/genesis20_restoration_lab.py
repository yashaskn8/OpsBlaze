"""Controlled *new* evidence protocol: observational twins, matched local restorations, sham pairs.

Truth is used to synthesize readings and by the grader, never in estimator input.
Every site is attempted, including clean sites (no oracle-selected target).
"""
import json
import random
from collections import Counter
from .genesis20_restoration import PairedReading, assess_local_effects


def simulate(seed=270101):
    rng=random.Random(seed)
    counts=Counter()
    for trial in range(48):
        n=5
        sites=tuple(f"channel-{i}" for i in range(n))
        blocks=("a","b","c")
        edges=[(u,v,rng.choice((-1,1))) for v in range(1,n) for u in range(v) if rng.random()<.4]
        eligible=rng.sample(range(n),rng.randint(2,3))
        floor,err=(4,1) if trial%2==0 else (2,2)
        signal=tuple(rng.choice((-1,1))*rng.randint(floor,floor+3) if i in eligible else 0 for i in range(n))
        exog={b:tuple(rng.randint(-8,8) for _ in sites) for b in blocks}
        def observe(noise, driver, local, edges=edges):
            v=[x+u+a for x,u,a in zip(noise,driver,local,strict=True)]
            for i,j,k in edges: v[j]+=k*v[i]
            return tuple(v)
        before_by_block={}
        truths=set()
        for mechanism, members in (("local",eligible),("shared",()),("mixed",eligible[:1])):
            local=tuple(signal[i] if i in members else 0 for i in range(n))
            shared=tuple(s-l for s,l in zip(signal,local,strict=True))
            truth=tuple(s for s,x in zip(sites,local,strict=True) if x)
            truths.add(truth)
            observations=[]
            for b in blocks:
                base=observe(exog[b],shared,local)
                before_by_block.setdefault(b,base)
                if base!=before_by_block[b]:
                    raise AssertionError("twins have different passive data")
                for j,s in enumerate(sites):
                    # Hyperparameters, incidence, responses, exogenous snapshot and
                    # common-shock vector are identical; alter ONLY local mechanism j.
                    changed=local[:j]+(0,)+local[j+1:]
                    after=observe(exog[b],shared,changed)
                    sham=observe(exog[b],shared,local)
                    if base[j]-after[j]!=local[j] or sham!=base:
                        raise AssertionError("test fixture failed exclusion restriction")
                    observations.append(PairedReading(s,b,f"{b}/{s}",base[j],after[j]+rng.randint(-err,err),
                                                      base[j],sham[j]+rng.randint(-err,err)))
            result=assess_local_effects(sites,blocks,tuple(observations),paired_error=err,
                                        effect_floor=floor,matched_design_attested=True)
            counts["n"]+=1
            counts["charged_restored_pairs"]+=len(observations)
            counts["charged_sham_pairs"]+=len(observations)
            counts[f"{mechanism}_n"]+=1
            counts["complete"]+=result.status=="conditional_local_support"
            counts["complete_correct"]+=result.status=="conditional_local_support" and result.forced==truth
            counts["wrong_complete"]+=result.status=="conditional_local_support" and result.forced!=truth
            counts["containment_failures"]+=not set(result.forced)<=set(truth)<=set(result.possible)
            counts[f"{mechanism}_correct"]+=result.status=="conditional_local_support" and result.forced==truth
            counts["partial"]+=result.status=="partially_identified"
        if len(truths)!=3:
            raise AssertionError("expected three distinct compatible local supports")
        counts["passive_identifiable"]+=3*int(len(truths)==1)
    return counts

if __name__=="__main__":
    print(json.dumps(simulate(),sort_keys=True))
