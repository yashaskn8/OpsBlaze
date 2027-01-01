"""Controlled red-team experiments: the new evidence model and its explicit limits."""
from collections import Counter
import json
import random

from .genesis19_enterprise_route import bounded_route_origins
from .genesis20_restoration import PairedReading, assess_local_effects
from .genesis21_bounded_nuisance import ControlledPair, project_local_effects, ScopedPathRead, robust_paths


def paired(seed=210231):
    rng=random.Random(seed)
    output={}
    sites=("one","two","three","four")
    blocks=("a","b","c")
    for scenario in ("matched","drift_mismatch","cointervention","hostile_unbounded"):
        counts=Counter()
        for t in range(96):
            cap=3
            floor=rng.choice((3,4))
            mismatch=0 if scenario=="matched" else rng.choice((1,2))
            local_error=int(scenario=="cointervention")
            sham_error=rng.randint(0,1)
            loadings=tuple(rng.choice((-2,-1,0,1,2)) for _ in sites)
            theta=tuple(rng.choice((0,0,-floor,floor,floor+1)) for _ in sites)
            truth=tuple(s for s,a in zip(sites,theta,strict=True) if a)
            panel=[]; prior=[]
            for b in blocks:
                h=rng.randint(-cap,cap) if scenario!="matched" else 0
                g=rng.randint(max(-cap,h-mismatch),min(cap,h+mismatch))
                for s,a,coef in zip(sites,theta,loadings,strict=True):
                    nuisance=rng.randint(-local_error,local_error)
                    # The hostile scenario has no trusted bound. A hidden individual
                    # cointervention cancels or invents a local effect while shams
                    # look ordinary; no statistical estimator can authenticate that.
                    if scenario=="hostile_unbounded" and s=="one": nuisance=floor if not a else -a
                    d=a+coef*g+nuisance
                    sham=coef*h+rng.randint(-sham_error,sham_error)
                    key=f"{t}/{s}/{b}"
                    panel.append(ControlledPair("scope",b,s,key+"/restore",key+"/sham",d,sham))
                    prior.append(PairedReading(s,b,key,d,0,sham,0))
            old=assess_local_effects(sites,blocks,tuple(prior),paired_error=max(local_error,sham_error),
                                     effect_floor=floor,matched_design_attested=True)
            opts=dict(scope="scope",loadings=loadings,effect_floor=floor,drift_limit=cap,
                      mismatch_limit=mismatch,local_error=local_error,sham_error=sham_error,
                      grounded=scenario!="hostile_unbounded")
            results={"old_false_assumption":old,
                     "widened":project_local_effects(sites,blocks,tuple(panel),exact=False,**opts),
                     "joint":project_local_effects(sites,blocks,tuple(panel),**opts)}
            if scenario=="hostile_unbounded":
                # Demonstrate that a forged assumption attestation cannot be
                # discovered merely from internally consistent measurements.
                results["joint_false_attestation"]=project_local_effects(sites,blocks,tuple(panel),
                                                                        **dict(opts,grounded=True))
            for tag,r in results.items():
                counts[tag+"_complete"]+=r.status=="conditional_local_support"
                counts[tag+"_correct"]+=r.status=="conditional_local_support" and r.forced==truth
                counts[tag+"_incorrect"]+=r.status=="conditional_local_support" and r.forced!=truth
                counts[tag+"_containment_failure"]+=r.status in ("partially_identified","conditional_local_support") and not set(r.forced)<=set(truth)<=set(r.possible)
                counts[tag+"_no_supported_set"]+=r.status not in ("partially_identified","conditional_local_support")
            counts["n"]+=1
        output[scenario]=dict(counts)
    return output


def routes(seed=210232):
    rng=random.Random(seed)
    totals=Counter()
    opts=dict(minimum_effect=1,maximum_effect=3,max_faults=2,intercept_limit=2,hypothesis_budget=32)
    for case in range(192):
        n=rng.randint(3,5)
        true=tuple(sorted(rng.sample(range(n),rng.randint(0,2))))
        strength={j:rng.randint(1,3) for j in true}
        persistent=rng.randint(0,2)
        paths=[]; lower=[]; upper=[]; unref=[]; reference=[]
        for i in range(5):
            path=tuple(rng.randint(0,1) for _ in range(n))
            delta=rng.randint(-2,2)
            value=persistent+sum(path[j]*strength[j] for j in true)+delta+rng.randint(-1,1)
            paths.append(path); lower.append(value-1);upper.append(value+1)
            # The independent reference is a calibrated, same-epoch bounded
            # observation of delta—not the true latent resource support.
            proxy=delta+rng.randint(-1,1)
            a,z=max(-2,proxy-1),min(2,proxy+1)
            unref.append(ScopedPathRead("s","epoch",str(i),path,value-1,value+1))
            reference.append(ScopedPathRead("s","epoch",str(i),path,value-1,value+1,(a,z)))
        options=dict(scope="s",epoch="epoch",drift_slack=2,reference_grounded=True,**opts)
        arms={"old":bounded_route_origins(paths,lower,upper,**opts),
              "widened":robust_paths(tuple(unref),**options),
              "reference":robust_paths(tuple(reference),**options)}
        for tag,r in arms.items():
            s=r.possible_supports
            totals[tag+"_correct"]+=s==(true,)
            totals[tag+"_wrong_unique"]+=len(s)==1 and s!=(true,)
            totals[tag+"_lost_true"]+=true not in s
            totals[tag+"_ambiguous"]+=len(s)>1
            totals[tag+"_inconsistent"]+=r.status=="inconsistent"
        totals["n"]+=1
        totals["extra_reference_reads"]+=len(reference)
    return dict(totals)


if __name__=="__main__":
    print(json.dumps({"pairs":paired(),"routes":routes()},sort_keys=True,indent=2))
