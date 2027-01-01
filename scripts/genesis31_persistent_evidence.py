"""Narrow, exact persistent linear response model for the SAME paired-read library.

The caller must independently qualify stable finite edge-gain and active-shift
grids. This is a structural assumption SIMPLER than the prior broad response
envelope, not stronger evidence obtained merely by a signature or better rank.
No physical actions, calibration acquisition, operational I/O, or certification.
"""
from dataclasses import asdict,dataclass
from fractions import Fraction
from functools import lru_cache
import hashlib
from itertools import product
import json
import math

from .genesis26_graph_evidence import (
    _ancestors,_consistent_mask,_int,_range,project_graph_evidence,
)
from .genesis28_regime_support import _topological


@dataclass(frozen=True,slots=True)
class PersistentContract:
    plan_digest: str
    gains: tuple[int,...]
    strengths: tuple[int,...]


@dataclass(frozen=True,slots=True)
class Decision:
    status: str
    supports: tuple[tuple[str,...],...]=()
    graph_ids: tuple[int,...]=()
    next_read: str | None=None
    worst_labels: int | None=None
    cost: int | None=None
    branch_policy: tuple[tuple[int | None,str | None],...]=()
    assignments: int=0
    causal_certified: bool=False


class _Limit(Exception):
    pass


def contract_hash(c):
    if type(c) is not PersistentContract or type(c.plan_digest) is not str or len(c.plan_digest)!=64:
        raise ValueError("invalid persistent model binding")
    for grid in (c.gains,c.strengths):
        if (type(grid) is not tuple or not 1<=len(grid)<=6 or any(not _int(x,-8,8) or x==0 for x in grid)
                or len(set(grid))!=len(grid)):
            raise ValueError("externally calibrated finite nonzero grid required")
    return hashlib.sha256(json.dumps(asdict(c),sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _bits(mask):
    while mask:
        bit=mask&-mask
        yield bit.bit_length()-1
        mask^=bit


def persistent_evidence(*,plan,pinned_plan_hash,contract,pinned_contract_hash,responses,now,
                        consumed_challenges,authenticated_inputs,grounded_family,grounded_restoration,grounded_bounds,
                        grounded_persistence,budget=0,reads=2,target="support",
                        assignment_limit=100000,world_limit=10000,work_limit=2_000_000):
    """Share exact gain and local magnitude assignments across every read.

    Contrast propagation is linear through each candidate DAG, the same
    nonzero magnitudes persist, and the same matched nuisance variable is used
    across each block. This is a strict submodel of the prior broad calibrated
    response envelope. No observer, simulation generator or latent true model
    is consulted for inference. If requested, exact quotient minimax over
    two future preapproved readouts uses only currently feasible parameter
    signatures. No recommendation follows unfinished search.
    """
    def reject(status):
        return Decision(status)
    if grounded_persistence is not True:
        return reject("unsupported_persistent_response_contract")
    if (target not in ("support","graph") or not _int(reads,0,2) or not _int(budget,0,100)
            or not _int(assignment_limit,1,100000) or not _int(world_limit,1,10000)
            or not _int(work_limit,1,2_000_000)):
        return reject("invalid_persistent_profile")
    try:
        if contract_hash(contract)!=pinned_contract_hash or contract.plan_digest!=pinned_plan_hash:
            return reject("unbound_persistent_contract")
    except (ValueError,TypeError):
        return reject("invalid_persistent_contract")
    base=project_graph_evidence(plan=plan,pinned_plan_hash=pinned_plan_hash,responses=responses,now=now,
            consumed_challenges=consumed_challenges,authenticated_inputs=authenticated_inputs,
            grounded_family=grounded_family,grounded_restoration=grounded_restoration,
            grounded_bounds=grounded_bounds,budget=0,work_limit=work_limit)
    if not base.status.startswith("model_conditional"):
        return reject(base.status)
    p=plan
    if len(p.nodes)>8 or any(len(g)>10 for g in p.graphs):
        return reject("outside_bounded_linear_profile")
    upper=sum(len(contract.gains)**len(p.graphs[g])*sum(len(contract.strengths)**len(s) for s in base.supports)
              for g in base.compatible_graphs)
    if upper>assignment_limit:
        return reject("persistent_assignments_incomplete")
    blocks={b:i for i,(b,_,_) in enumerate(p.blocks)}
    designs={d.id:d for d in p.designs}
    measured={r.read_id:(r.lower,r.upper) for r in responses}
    menu=tuple(sorted(d.id for d in p.designs if d.id not in measured and d.cuts and d.cost<=budget))
    masks_full=(1<<(2*p.nuisance_bound+1))-1
    survivors=[]
    examined=0
    work=0
    def charge(n=1):
        nonlocal work
        work+=n
        if work>work_limit:
            raise _Limit
    try:
        for g in base.compatible_graphs:
            graph=p.graphs[g]
            ancestors=_ancestors(p.nodes,graph)
            order,parents=_topological(p.nodes,graph)
            for gains in product(contract.gains,repeat=len(graph)):
                for s in base.supports:
                    for values in product(contract.strengths,repeat=len(s)):
                        examined+=1;charge()
                        shifts=dict(zip(s,values,strict=True))
                        predicted={}
                        cached={}
                        for d in p.designs:
                            mask=d.restored
                            if mask not in cached:
                                contrast={}
                                for v in order:
                                    contrast[v]=(shifts.get(v,0) if v in mask else 0)+sum(
                                        gains[k]*contrast[u] for u,k in parents[v])
                                cached[mask]=contrast
                            value=cached[mask][d.endpoint]
                            a,z=_range(d,bool(set(s).intersection(mask,ancestors[d.endpoint])))
                            charge()
                            if not a<=value<=z:
                                break
                            predicted[d.id]=value
                        else:
                            masks=[masks_full]*len(blocks)
                            for key,band in measured.items():
                                d=designs[key];i=blocks[d.block]
                                charge(masks[i].bit_count())
                                value=predicted[key]
                                masks[i]=_consistent_mask(d,band,(value,value),p.nuisance_bound,masks[i])
                                if not masks[i]:
                                    break
                            else:
                                survivors.append((g,s,predicted,tuple(masks)))
    except _Limit:
        return reject("persistent_projection_incomplete")
    if not survivors:
        return reject("persistent_model_contradicted")
    supports=tuple(sorted({s for _,s,_,_ in survivors}))
    graphs=tuple(sorted({g for g,_,_,_ in survivors}))
    labels=supports if target=="support" else graphs

    def answer(status,key=None,worst=None,cost=None,policy=()):
        return Decision(status,supports,graphs,key,worst,cost,policy,examined,False)

    if len(labels)==1 or not menu or not reads:
        return answer("model_conditional",worst=len(labels),cost=0)
    sigs=set(); point_count=0
    try:
        for g,s,predicted,masks in survivors:
            for nuisance in product(*[tuple(_bits(mask)) for mask in masks]):
                point_count+=1;charge()
                if point_count>world_limit:
                    raise _Limit
                signature=[]
                for key in menu:
                    d=designs[key]; z=predicted[key]; mask=0
                    endpoints=(-math.inf,*d.cuts,math.inf)
                    for i,(lo,hi) in enumerate(zip(endpoints[:-1],endpoints[1:],strict=True)):
                        charge()
                        if _consistent_mask(d,(lo+1,hi),(z,z),p.nuisance_bound,1<<nuisance[blocks[d.block]]):
                            mask|=1<<i
                    signature.append(mask)
                sigs.add((s if target=="support" else g,tuple(signature)))
        worlds=tuple(sorted(sigs))
        normal=(1<<len(worlds))-1
        label_masks={}
        for i,(label,_) in enumerate(worlds):
            label_masks[label]=label_masks.get(label,0)|(1<<i)
        bins=[]
        for j,key in enumerate(menu):
            cuts=designs[key].cuts
            bins.append(tuple((sum(1<<i for i,(_,sig) in enumerate(worlds) if sig[j]&(1<<b)),
                         cuts[b] if b<len(cuts) else None) for b in range(len(cuts)+1)))
        @lru_cache(maxsize=8192)
        def solve(state,available,left,money):
            charge()
            n=sum(bool(state&x) for x in label_masks.values())
            best=(n,Fraction(n),0,"",())
            if not left or n==1:
                return best
            for j in available:
                d=designs[menu[j]]
                if d.cost>money:continue
                parts=tuple((mask&state,upper) for mask,upper in bins[j] if mask&state)
                if all(child==state for child,_ in parts):continue
                left_menu=tuple(k for k in available if k!=j)
                outcomes=tuple((u,solve(child,left_menu,left-1,money-d.cost)) for child,u in parts)
                option=(max(v[0] for _,v in outcomes),
                        sum((v[1] for _,v in outcomes),Fraction())/len(outcomes),
                        d.cost+max(v[2] for _,v in outcomes),menu[j],
                        tuple((u,v[3] or None) for u,v in outcomes))
                if option[:4]<best[:4]:
                    best=option
            return best
        result=solve(normal,tuple(range(len(menu))),reads,budget)
    except _Limit:
        return answer("planning_incomplete")
    return answer("model_conditional",result[3] or None,result[0],result[2],result[4])
