"""Offline synthetic quorum experiments. Generated signing keys are disposable."""
from collections import Counter
from dataclasses import replace
import hashlib
import json
import random

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .genesis22_evidence_admission import Experiment, Receipt, _auth_bytes, _canonical, _scope, experiment_hash, receipt_manifest
from .genesis23_public_evidence import PublicSource, public_registry_hash
from .genesis24_quorum import ObserverPolicy, policy_hash, project_quorum


def fixture(n=5,f=1,blind=0,sites=("x","y"),loadings=(1,2),floor=3):
    ids=tuple("observer-"+str(i) for i in range(n))
    keys={key:Ed25519PrivateKey.generate() for key in (*ids,"target","sham","operator","review")}
    registry=tuple(PublicSource(key,"lab",key+"-principal","control" if key in ids else key,
                   v.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw),0,2000) for key,v in keys.items())
    plan=Experiment("lab","experiment","epoch","challenge","conditional-model",sites,loadings,
                    (("b1",100,110),("b2",120,130)),200,80,floor,4,8,3,3)
    policy=ObserverPolicy(experiment_hash(plan),ids,"same-calibrated-quantity",f,blind,blind)
    return keys,registry,plan,policy


def sign(keys,plan,source,role,site,block,identity,body,issued=150):
    data=_canonical(body)
    r=Receipt(source,role,_scope(plan),site,block,identity,issued,data,hashlib.sha256(data).hexdigest(),b"")
    return replace(r,mac=keys[source].sign(_auth_bytes(r)))


def assemble(keys,registry,plan,policy,panels):
    """panels contain target/sham differences and independent observer band dictionaries."""
    rows=[]
    times={b:(start,end) for b,start,end in plan.blocks}
    for s,b,d,sham,reports in panels:
        start,end=times[b]; win=dict(start=start,end=end)
        t,z,o=(s+":"+b+":"+k for k in ("target","sham","operator"))
        rows.append(sign(keys,plan,"target","target",s,b,t,dict(win,before=d,after=0)))
        rows.append(sign(keys,plan,"sham","sham",s,b,z,dict(win,before=sham,after=0)))
        rows.append(sign(keys,plan,"operator","operator",s,b,o,dict(win,target=t,sham=z,operation="local_mechanism_restore")))
        for observer,bands in reports.items():
            names=("common_restore","common_sham","local_residual","sham_residual")
            coverage="calibrated_physical_channels" if bands is not None else "unknown"
            readings=dict(zip(names,bands if bands is not None else (None,)*4,strict=True))
            rows.append(sign(keys,plan,observer,"control",s,b,s+":"+b+":"+observer,
                             dict(win,target=t,sham=z,operation=o,basis=policy.basis,coverage=coverage,**readings)))
    return review(keys,plan,policy,rows)


def review(keys,plan,policy,rows):
    r=sign(keys,plan,"review","review","panel","panel","review",dict(manifest=receipt_manifest(tuple(rows)),
           method=plan.method,experiment=experiment_hash(plan),policy=policy_hash(policy),
           status="conditional_observer_review"),160)
    return (*rows,r)


def run(registry,plan,policy,rows,**overrides):
    return project_quorum(**dict(dict(registry=registry,pinned_registry_hash=public_registry_hash(registry),
          experiment=plan,pinned_experiment_hash=experiment_hash(plan),policy=policy,pinned_policy_hash=policy_hash(policy),
          receipts=rows,now=170,consumed_challenges=frozenset()),**overrides))


def evaluate(seed=24001):
    rng=random.Random(seed)
    totals={}
    for scenario in ("calibrated","one_corrupt","hidden_outside_one_corrupt","hidden_outside_four_collude"):
        keys,registry,p,policy=fixture(blind=0)
        naive=replace(policy,max_corrupt=0)
        counts=Counter()
        for trial in range(48):
            effects=(0,rng.choice((-3,3,4))) if scenario.startswith("hidden") else tuple(rng.choice((-3,0,3,4)) for _ in p.sites)
            truth=tuple(s for s,v in zip(p.sites,effects,strict=True) if v)
            panels=[]
            for b,_,_ in p.blocks:
                g,h=rng.randint(-1,1),rng.randint(-1,1)
                for s,a,coef in zip(p.sites,effects,p.loadings,strict=True):
                    e=4 if scenario.startswith("hidden") and s=="x" else rng.randint(-1,1)
                    v=rng.randint(-1,1)
                    real=(g,h,e,v)
                    honest=tuple([q,q] for q in real)
                    reports={observer:honest for observer in policy.observers}
                    if scenario=="one_corrupt":
                        reports[policy.observers[0]]=tuple([q,q] for q in (g,h,e+5,v))
                    elif scenario.startswith("hidden") and s=="x":
                        culprits=policy.observers[:4 if scenario.endswith("collude") else 1]
                        for obs in culprits:
                            reports[obs]=tuple([q,q] for q in (g,h,0,v))
                    panels.append((s,b,a+coef*g+e,coef*h+v,reports))
            rows=assemble(keys,registry,p,policy,panels)
            for label,q in (("robust",policy),("unanimous",naive)):
                # A valid review binds each predeclared policy; all source measurements
                # remain unchanged between the two policy arms.
                result=run(registry,p,q,review(keys,p,q,rows[:-1]))
                counts[label+"_unsupported"]+=result.status=="unsupported"
                complete=result.status=="model_conditional_complete"
                counts[label+"_correct"]+=complete and result.forced==truth
                counts[label+"_wrong"]+=complete and result.forced!=truth
                counts[label+"_certificate"]+=result.causally_certified
                counts[label+"_partial"]+=result.status=="model_conditional_partial"
            counts["n"]+=1
        totals[scenario]=dict(counts)
    return totals


if __name__=="__main__":
    print(json.dumps(evaluate(),sort_keys=True,indent=2))
