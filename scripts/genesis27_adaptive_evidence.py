"""Exact bounded contingent planning over conditional graph/response worlds.

A prospective branch narrows the same graph, support and shared block nuisance;
it does not combine independent marginal outcomes. No observations, actions or
external systems are acquired here. Calibration/graph completeness remains
externally grounded, and a recommendation is not a causal certification.
"""
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import math

from .genesis26_graph_evidence import (
    _ancestors, _consistent_mask, _int, _range, project_graph_evidence,
)


@dataclass(frozen=True,slots=True)
class AdaptiveDecision:
    status: str
    feasible_supports: tuple[tuple[str,...],...] = ()
    next_read: str | None = None
    worst_supports: int | None = None
    mean_supports: float | None = None
    worst_cost: int | None = None
    branch_policy: tuple[tuple[int | None,str | None],...] = ()
    causal_certified: bool = False


class _Limit(Exception):
    """Incomplete planning is not a bounded claim."""


def plan_adaptive_evidence(*,plan,pinned_plan_hash,responses,now,consumed_challenges,
                           authenticated_inputs,grounded_family,grounded_restoration,grounded_bounds,
                           budget=0,reads=2,work_limit=2_000_000):
    """Minimize over all permitted policies with at most two future reads.

    Minimax worst final number of distinct origin-support labels; tie by exact
    rational recursive uniform-branch mean ambiguity, then worst accumulated
    paid cost, then read ID. Uniform branch averaging is a tie convention, not
    a distribution over actual incidents. Stop is always allowed. The first
    branch policy lists possible bin upper endpoints (None for positive tail)
    and a contingent second read; actual observations must be independently
    admitted and the final support projection re-run through the base solver.
    Each phase is independently work-bounded. A failed planning phase emits
    no strategy guarantee or recommendation.
    """
    if not _int(reads,0,2) or not _int(budget,0,100) or not _int(work_limit,1,2_000_000):
        return AdaptiveDecision("invalid_planning_budget")
    base=project_graph_evidence(plan=plan,pinned_plan_hash=pinned_plan_hash,responses=responses,now=now,
            consumed_challenges=consumed_challenges,authenticated_inputs=authenticated_inputs,
            grounded_family=grounded_family,grounded_restoration=grounded_restoration,
            grounded_bounds=grounded_bounds,budget=0,work_limit=work_limit)
    if not base.status.startswith("model_conditional"):
        return AdaptiveDecision(base.status)
    labels=base.supports
    if len(labels)==1 or not reads or not budget:
        return AdaptiveDecision("model_conditional",labels,worst_supports=len(labels),mean_supports=float(len(labels)),worst_cost=0)
    p=plan
    block_index={b:i for i,(b,_,_) in enumerate(p.blocks)}
    designs={d.id:d for d in p.designs}
    measured={r.read_id:(r.lower,r.upper) for r in responses}
    todo=tuple(sorted(d.id for d in p.designs if d.id not in measured and d.cuts and d.cost<=budget))
    ancestors=tuple(_ancestors(p.nodes,g) for g in p.graphs)
    full=(1<<(2*p.nuisance_bound+1))-1
    work=0
    def charge(count=1):
        nonlocal work
        work+=count
        if work>work_limit:
            raise _Limit

    @lru_cache(maxsize=32768)
    def possible_mask(g,s,key,lo,hi,mask):
        charge(mask.bit_count()+1)
        d=designs[key]
        response_range=_range(d,bool(set(s).intersection(d.restored,ancestors[g][d.endpoint])))
        return _consistent_mask(d,(lo,hi),response_range,p.nuisance_bound,mask)

    worlds=[]
    try:
        # Reconstruct per-world nuisance masks rather than crossing the base
        # projection's surviving graph/label marginals independently.
        for g in base.compatible_graphs:
            for s in labels:
                masks=[full]*len(block_index)
                for key,(lo,hi) in measured.items():
                    block=block_index[designs[key].block]
                    masks[block]=possible_mask(g,s,key,lo,hi,masks[block])
                    if not masks[block]:
                        break
                else:
                    worlds.append((g,s,tuple(masks)))
        if tuple(sorted({s for _,s,_ in worlds}))!=labels:
            return AdaptiveDecision("reconstructed_worlds_disagree",labels)

        @lru_cache(maxsize=4096)
        def branches(state,key):
            d=designs[key]; block=block_index[d.block]
            endpoints=(-math.inf,*d.cuts,math.inf)
            result=[]
            for lo,hi in zip(endpoints[:-1],endpoints[1:],strict=True):
                narrowed=[]
                for g,s,masks in state:
                    charge()
                    possible=possible_mask(g,s,key,lo+1,hi,masks[block])
                    if possible:
                        narrow=masks[:block]+(possible,)+masks[block+1:]
                        narrowed.append((g,s,narrow))
                if narrowed:
                    result.append((None if hi==math.inf else hi,tuple(narrowed)))
            return tuple(result)

        # Internal value is (worst, exact mean, cost, chosen key, child plan).
        @lru_cache(maxsize=8192)
        def solve(state,menu,left,money):
            charge()
            n=len({s for _,s,_ in state})
            best=(n,Fraction(n),0,"",())
            if n<=1 or not left:
                return best
            for key in menu:
                d=designs[key]
                if d.cost>money:
                    continue
                parts=branches(state,key)
                if not parts or all(child==state for _,child in parts):
                    continue
                remaining=tuple(x for x in menu if x!=key)
                child_solutions=tuple((upper,solve(child,remaining,left-1,money-d.cost)) for upper,child in parts)
                score=(max(sol[0] for _,sol in child_solutions),
                       sum((sol[1] for _,sol in child_solutions),Fraction())/len(child_solutions),
                       d.cost+max(sol[2] for _,sol in child_solutions),key,
                       tuple((upper,sol[3] or None) for upper,sol in child_solutions))
                if score[:4]<best[:4]:
                    best=score
            return best

        result=solve(tuple(worlds),todo,reads,budget)
    except _Limit:
        return AdaptiveDecision("planning_incomplete",labels)
    finally:
        possible_mask.cache_clear()
    worst,mean,cost,key,policy=result
    return AdaptiveDecision("model_conditional",labels,key or None,worst,float(mean),cost,policy)
