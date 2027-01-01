"""Controlled authentication/admission experiment. Fixture keys are public test data."""
from collections import Counter
from dataclasses import replace
import hashlib
import hmac
import json
import random

from .genesis21_bounded_nuisance import ControlledPair, project_local_effects
from .genesis21_nuisance_lab import paired
from .genesis22_evidence_admission import (
    ROLES, Source, Experiment, Receipt, registry_hash, experiment_hash,
    receipt_manifest, admit_evidence, _canonical, _auth_bytes,
)


def fixture(sites=("x","y"),loadings=(1,2),floor=3,cap=3,mismatch=1,local=1,sham=1):
    registry=tuple(Source(role,role+"-independent-fixture",role,
                         hashlib.sha256(("PUBLIC TEST FIXTURE:"+role).encode()).digest(),0,2000) for role in ROLES)
    plan=Experiment("lab","paired-restoration","epoch","challenge","integer-bounds-v1",sites,loadings,
                    (("a",100,110),("b",120,130),("c",140,150)),200,80,floor,cap,mismatch,local,sham)
    return registry,plan


def signed(registry,plan,role,s,b,identity,data,issued=155):
    source=next(k for k in registry if k.role==role)
    body=_canonical(data)
    r=Receipt(source.id,role,(plan.tenant,plan.experiment,plan.epoch,plan.challenge),s,b,identity,issued,
              body,hashlib.sha256(body).hexdigest(),b"")
    return replace(r,mac=hmac.digest(source.key,_auth_bytes(r),"sha256"))


def add_review(registry,plan,rows):
    review={"manifest":receipt_manifest(tuple(rows)),"method":plan.method,
            "experiment":experiment_hash(plan),"status":"bounded_model_conditionally_supported"}
    return (*rows,signed(registry,plan,"review","panel","panel","review",review,160))


def make_rows(registry,plan,panels,mode="honest"):
    """Each panel record includes planted control instrument measurements, not hidden labels."""
    rows=[]
    windows={b:(start,end) for b,start,end in plan.blocks}
    for s,b,d,sham,g,h,e,v in panels:
        start,end=windows[b]
        window=dict(start=start,end=end)
        t,z,o,c=(s+":"+b+":"+role for role in ROLES[:-1])
        rows.append(signed(registry,plan,"target",s,b,t,dict(window,before=d,after=0)))
        rows.append(signed(registry,plan,"sham",s,b,z,dict(window,before=sham,after=0)))
        rows.append(signed(registry,plan,"operator",s,b,o,
                           dict(window,target=t,sham=z,operation="local_mechanism_restore")))
        if mode=="hidden":
            e=0  # Dishonest trusted control signs a plausible but false measurement.
        coverage="unobserved" if mode=="unknown" else "externally_calibrated_observed_channels"
        rows.append(signed(registry,plan,"control",s,b,c,dict(window,target=t,sham=z,operation=o,
                    coverage=coverage,common_restore=[g,g],common_sham=[h,h],local_residual=[e,e],sham_residual=[v,v])))
    return add_review(registry,plan,rows)


def evaluate(registry,plan,rows,**kwargs):
    opts=dict(registry=registry,pinned_registry_hash=registry_hash(registry),experiment=plan,
              pinned_experiment_hash=experiment_hash(plan),receipts=rows,now=170,
              consumed_challenges=frozenset())
    return admit_evidence(**dict(opts,**kwargs))


def redteam(seed=210231):
    original=paired(seed)
    rng=random.Random(seed)
    sites=("one","two","three","four")
    blocks=("a","b","c")
    totals={}
    for scenario in ("matched","drift_mismatch","cointervention","hostile_unbounded"):
        counts=Counter()
        for t in range(96):
            cap=3
            floor=rng.choice((3,4)); mismatch=0 if scenario=="matched" else rng.choice((1,2))
            local_error=int(scenario=="cointervention"); sham_error=rng.randint(0,1)
            loadings=tuple(rng.choice((-2,-1,0,1,2)) for _ in sites)
            theta=tuple(rng.choice((0,0,-floor,floor,floor+1)) for _ in sites)
            truth=tuple(s for s,a in zip(sites,theta,strict=True) if a)
            panels=[]; earlier=[]
            for b in blocks:
                h=rng.randint(-cap,cap) if scenario!="matched" else 0
                g=rng.randint(max(-cap,h-mismatch),min(cap,h+mismatch))
                for s,a,coef in zip(sites,theta,loadings,strict=True):
                    e=rng.randint(-local_error,local_error)
                    if scenario=="hostile_unbounded" and s=="one": e=floor if not a else -a
                    d=a+coef*g+e
                    v=rng.randint(-sham_error,sham_error); sham=coef*h+v
                    panels.append((s,b,d,sham,g,h,e,v))
                    key=f"{t}/{s}/{b}"
                    earlier.append(ControlledPair("scope",b,s,key+"/restore",key+"/sham",d,sham))
            old=project_local_effects(sites,blocks,tuple(earlier),scope="scope",loadings=loadings,
                    effect_floor=floor,drift_limit=cap,mismatch_limit=mismatch,local_error=local_error,
                    sham_error=sham_error,grounded=True)
            counts["old_complete"]+=old.status=="conditional_local_support"
            counts["old_wrong_complete"]+=old.status=="conditional_local_support" and old.forced!=truth
            registry,plan=fixture(sites,loadings,floor,cap,mismatch,local_error,sham_error)
            modes=("honest","unknown","hidden") if scenario=="hostile_unbounded" else ("honest",)
            for mode in modes:
                result=evaluate(registry,plan,make_rows(registry,plan,panels,mode))
                counts[mode+"_unsupported"]+=result.status=="unsupported"
                counts[mode+"_complete"]+=result.status=="model_conditional_complete"
                counts[mode+"_wrong_complete"]+=result.status=="model_conditional_complete" and result.forced!=truth
                counts[mode+"_causally_certified"]+=result.causally_certified
                counts[mode+"_correct_complete"]+=result.status=="model_conditional_complete" and result.forced==truth
                counts[mode+"_reason_"+result.detail]+=1
            counts["n"]+=1
        if scenario=="hostile_unbounded":
            assert counts["old_wrong_complete"]==original[scenario]["joint_false_attestation_incorrect"]==92
        totals[scenario]=dict(counts)
    return totals


if __name__=="__main__":
    print(json.dumps(redteam(),sort_keys=True,indent=2))
