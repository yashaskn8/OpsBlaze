"""Bounded exact resolution-first contingent design over observational signatures.

No calibration, collection, or intervention occurs. Equal weight per target label
is a deterministic design convention, not a real distribution over incidents.
Signature-world guarantees are conditional on the externally grounded finite model.
"""
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from itertools import product
import math

from .genesis26_graph_evidence import (
    _ancestors,_consistent_mask,_int,_range,project_graph_evidence,
)


@dataclass(frozen=True,slots=True)
class Decision:
    status: str
    target: str
    labels: tuple=()
    next_read: str | None=None
    worst_labels: int | None=None
    guaranteed_mass: float | None=None
    possible_mass: float | None=None
    cost: int | None=None
    unavoidable_signatures: int | None=None
    signature_count: int | None=None
    branch_policy: tuple[tuple[int | None,str | None],...]=()
    causal_certified: bool=False


class _Limit(Exception):
    pass


def _bits(mask):
    while mask:
        bit=mask&-mask
        yield bit.bit_length()-1
        mask^=bit


def plan_identification(*,plan,pinned_plan_hash,responses,now,consumed_challenges,
                        authenticated_inputs,grounded_family,grounded_restoration,grounded_bounds,
                        budget=0,reads=2,target="support",objective="resolution",
                        work_limit=2_000_000,world_limit=10_000,frontier_limit=2048):
    """Exact two-read graph/support-label design with adversarial outcome overlap.

    Collapse equivalent point-nuisance worlds by target label and entire
    permitted observation signature. For a proposed contingent policy a world
    is guaranteed-resolved only if EVERY feasible sequence results in a unique
    target label. Optimize label-normalized guaranteed resolution mass, then
    possible resolution mass, then worst remaining labels/cost. Every branch
    choice is optimized jointly by a non-dominated set frontier, not independent
    greedy maximization. The minimax comparator uses the same quotient and
    feasible outcomes, optimizing worst then uniform-branch mean ambiguity.
    A pair of differing labels sharing a feasible outcome at EVERY available
    read is an adversarial indistinguishability witness even without a cost cap.
    That proves lack of guaranteed resolution, not impossibility of actual
    unique outcomes. Search exhaustion withholds a policy and its guarantee.
    """
    def reject(reason,labels=()):
        return Decision(reason,target,labels)
    if (target not in ("graph","support") or objective not in ("resolution","minimax")
            or not _int(budget,0,100) or not _int(reads,0,2) or not _int(work_limit,1,2_000_000)
            or not _int(world_limit,1,10_000) or not _int(frontier_limit,1,4096)):
        return reject("invalid_policy_profile")
    base=project_graph_evidence(plan=plan,pinned_plan_hash=pinned_plan_hash,responses=responses,now=now,
              consumed_challenges=consumed_challenges,authenticated_inputs=authenticated_inputs,
              grounded_family=grounded_family,grounded_restoration=grounded_restoration,
              grounded_bounds=grounded_bounds,budget=0,work_limit=work_limit)
    if not base.status.startswith("model_conditional"):
        return reject(base.status)
    labels=base.supports if target=="support" else base.compatible_graphs
    p=plan
    designs={d.id:d for d in p.designs}
    measured={r.read_id:(r.lower,r.upper) for r in responses}
    menu=tuple(sorted(d.id for d in p.designs if d.id not in measured and d.cuts and d.cost<=budget))
    blocks={key:i for i,(key,_,_) in enumerate(p.blocks)}
    ancestors=tuple(_ancestors(p.nodes,g) for g in p.graphs)
    full=(1<<(2*p.nuisance_bound+1))-1
    work=0
    def charge(n=1):
        nonlocal work
        work+=n
        if work>work_limit:
            raise _Limit

    def signal(g,s,d):
        return _range(d,bool(set(s).intersection(d.restored,ancestors[g][d.endpoint])))

    signatures=set()
    point_count=0
    try:
        for g in base.compatible_graphs:
            for s in base.supports:
                masks=[full]*len(blocks)
                for key,band in measured.items():
                    d=designs[key]; i=blocks[d.block]
                    charge(masks[i].bit_count())
                    masks[i]=_consistent_mask(d,band,signal(g,s,d),p.nuisance_bound,masks[i])
                    if not masks[i]:
                        break
                else:
                    # For each read and possible value of its one shared block
                    # nuisance, project prospective bins without inventing a point signal.
                    bins={}
                    for key in menu:
                        d=designs[key]
                        endpoints=(-math.inf,*d.cuts,math.inf)
                        allowed={}
                        for b in _bits(masks[blocks[d.block]]):
                            mask=0
                            for i,(lo,hi) in enumerate(zip(endpoints[:-1],endpoints[1:],strict=True)):
                                charge()
                                if _consistent_mask(d,(lo+1,hi),signal(g,s,d),p.nuisance_bound,1<<b):
                                    mask|=1<<i
                            allowed[b]=mask
                        bins[key]=allowed
                    for nuisance in product(*[tuple(_bits(mask)) for mask in masks]):
                        point_count+=1;charge()
                        if point_count>world_limit:
                            raise _Limit
                        signatures.add((s if target=="support" else g,
                                        tuple(bins[key][nuisance[blocks[designs[key].block]]] for key in menu)))
        worlds=tuple(sorted(signatures))
        if tuple(sorted({label for label,_ in worlds}))!=labels:
            return reject("signature_projection_disagrees",labels)
        n=len(worlds)
        # Upper matrix of adversarial all-read overlap witnesses. Avoid
        # double-counting same-label duplicates; each signature counts once.
        unavoidable=set()
        for i,(label,sig) in enumerate(worlds):
            for j in range(i):
                other,osig=worlds[j]
                charge()
                if label!=other and all(a&b for a,b in zip(sig,osig,strict=True)):
                    unavoidable.add(i);unavoidable.add(j)
        label_counts=Counter(label for label,_ in worlds)
        weights=tuple(Fraction(1,label_counts[label]) for label,_ in worlds)
        universe=(1<<n)-1
        outcome_masks=[]
        label_masks={}
        for i,(label,sig) in enumerate(worlds):
            label_masks[label]=label_masks.get(label,0)|(1<<i)
        for j,key in enumerate(menu):
            cuts=designs[key].cuts
            outcome_masks.append(tuple((sum(1<<i for i,(_,sig) in enumerate(worlds) if sig[j]&(1<<b)),
                      cuts[b] if b<len(cuts) else None) for b in range(len(cuts)+1)))

        @lru_cache(maxsize=8192)
        def count_labels(state):
            return sum(bool(state&mask) for mask in label_masks.values())

        @lru_cache(maxsize=8192)
        def mass(state):
            return sum((weights[i] for i in _bits(state)),Fraction())

        def split(state,j):
            charge(len(outcome_masks[j]))
            return tuple((mask&state,upper) for mask,upper in outcome_masks[j] if mask&state)

        # Each result = guaranteed, possible, worst, mean, cost, key, policy.
        def stop(state):
            key_count=count_labels(state)
            solved=state if key_count==1 else 0
            return (solved,solved,key_count,Fraction(key_count),0,"",())

        def value_after_one(state,j):
            parts=split(state,j)
            g=state; p_mask=0; worst=0; total=0
            for child,_ in parts:
                n_label=count_labels(child)
                if n_label==1:
                    p_mask|=child
                else:
                    g&=~child
                worst=max(worst,n_label)
                total+=n_label
            return g,p_mask,worst,Fraction(total,len(parts)),designs[menu[j]].cost,menu[j],tuple((u,None) for _,u in parts)

        @lru_cache(maxsize=4096)
        def minimax(state,remaining,left,money):
            best=stop(state)
            if left==0 or count_labels(state)<=1:
                return best
            for j in remaining:
                d=designs[menu[j]]
                if d.cost>money: continue
                parts=split(state,j)
                if all(child==state for child,_ in parts): continue
                avail=tuple(k for k in remaining if k!=j)
                solved=tuple((child,u,minimax(child,avail,left-1,money-d.cost)) for child,u in parts)
                g=state;p_mask=0
                for child,_,res in solved:
                    g&=res[0]|~child
                    p_mask|=res[1]
                result=(g,p_mask,max(res[2] for _,_,res in solved),
                    sum((res[3] for _,_,res in solved),Fraction())/len(solved),
                    d.cost+max(res[4] for _,_,res in solved),menu[j],tuple((u,res[5] or None) for _,u,res in solved))
                if (result[2:5],result[5])<(best[2:5],best[5]):
                    best=result
            return best

        def resolution_key(t):
            return (-mass(t[0]),-mass(t[1]),t[2],t[4],t[5],tuple(x[1] or "" for x in t[6]))

        # For combining overlapping first branches, preserving only the locally
        # best mass can destroy an external world's guarantee. Keep every
        # non-dominated (G,P,worst,cost) combination, with deterministic policy.
        def pareto_insert(frontier,option):
            g,p_mask,worst,cost,policy=option
            remove=[]
            for i,(a,b,w,c,old) in enumerate(frontier):
                charge()
                if a|g==a and b|p_mask==b and w<=worst and c<=cost:
                    # Equal state is enough for optimal objective; choose a
                    # deterministic representative, not an unsupported strict win.
                    return
                if a|g==g and b|p_mask==p_mask and worst<=w and cost<=c:
                    remove.append(i)
            for i in reversed(remove):
                frontier.pop(i)
            frontier.append(option)
            if len(frontier)>frontier_limit:
                raise _Limit

        def resolution(state,remaining,left,money):
            best=stop(state)
            if not left or count_labels(state)<=1:
                return best
            for j in remaining:
                d=designs[menu[j]]
                if d.cost>money: continue
                if left==1:
                    v=value_after_one(state,j)
                    if resolution_key(v)<resolution_key(best):
                        best=v
                    continue
                parts=split(state,j)
                if all(child==state for child,_ in parts):
                    continue
                frontier=[(state,0,0,0,())]
                for child,upper in parts:
                    options=[stop(child)]
                    if count_labels(child)>1:
                        options.extend(value_after_one(child,k) for k in remaining if k!=j and designs[menu[k]].cost<=money-d.cost)
                    nxt=[]
                    for g,p_mask,w,c,policy in frontier:
                        for a,b,w2,_,c2,k,_ in options:
                            charge()
                            pareto_insert(nxt,(g&(a|~child),p_mask|b,max(w,w2),max(c,c2),(*policy,(upper,k or None))))
                    frontier=nxt
                for g,p_mask,w,c,policy in frontier:
                    value=(g,p_mask,w,Fraction(),d.cost+c,menu[j],policy)
                    if resolution_key(value)<resolution_key(best):
                        best=value
            return best

        remaining=tuple(range(len(menu)))
        answer=minimax(universe,remaining,reads,budget) if objective=="minimax" else resolution(universe,remaining,reads,budget)
        return Decision("model_conditional",target,labels,answer[5] or None,answer[2],float(mass(answer[0])),
                        float(mass(answer[1])),answer[4],len(unavoidable),n,answer[6],False)
    except _Limit:
        return reject("planning_incomplete",labels)
