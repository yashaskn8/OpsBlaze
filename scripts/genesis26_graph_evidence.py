"""Finite, conservative conditional inference using supplied matched interventions.

No actions, external I/O, automated acquisition, source authentication, or causal
certifications. A caller must independently establish graph-family completeness,
local-mechanism restoration fidelity, scope, and response/nuisance bounds.
"""
from dataclasses import asdict, dataclass
from itertools import combinations
import hashlib
import json
import math


def _name(v):
    return type(v) is str and 0<len(v)<=96 and v.isascii() and all(c.isalnum() or c in "-_.:" for c in v)


def _int(v,lo=0,hi=10**12):
    return type(v) is int and lo<=v<=hi


def _names(items,lo,hi):
    return type(items) is tuple and lo<=len(items)<=hi and all(_name(x) for x in items) and len(set(items))==len(items)


@dataclass(frozen=True,slots=True)
class ReadDesign:
    id: str
    restored: tuple[str,...]
    endpoint: str
    block: str
    loading: int
    error: int
    direction: int = 0
    minimum_response: int = 0
    maximum_response: int | None = None
    cost: int = 1
    cuts: tuple[int,...] = ()


@dataclass(frozen=True,slots=True)
class Plan:
    tenant: str
    experiment: str
    epoch: str
    challenge: str
    basis: str
    nodes: tuple[str,...]
    graphs: tuple[tuple[tuple[str,str],...],...]
    candidates: tuple[str,...]
    max_active: int
    blocks: tuple[tuple[str,int,int],...]
    nuisance_bound: int | None
    designs: tuple[ReadDesign,...]
    expires: int
    freshness: int


@dataclass(frozen=True,slots=True)
class Response:
    scope: tuple[str,str,str,str]
    basis: str
    read_id: str
    receipt_id: str
    captured: int
    lower: int
    upper: int


@dataclass(frozen=True,slots=True)
class World:
    graph: int
    support: tuple[str,...]
    # One compatible integer nuisance assignment per block.
    nuisances: tuple[tuple[str,int],...]


@dataclass(frozen=True,slots=True)
class Projection:
    status: str
    supports: tuple[tuple[str,...],...] = ()
    possible_origins: tuple[str,...] = ()
    forced_origins: tuple[str,...] = ()
    ruled_out: tuple[str,...] = ()
    compatible_graphs: tuple[int,...] = ()
    ambiguity_witnesses: tuple[World,...] = ()
    next_read: str | None = None
    next_worst_supports: int | None = None
    causal_certified: bool = False


def _scope(p):
    return p.tenant,p.experiment,p.epoch,p.challenge


def _ancestors(nodes,graph):
    if (type(graph) is not tuple or any(type(edge) is not tuple or len(edge)!=2
            or edge[0] not in nodes or edge[1] not in nodes or edge[0]==edge[1] for edge in graph)
            or len(set(graph))!=len(graph)):
        raise ValueError("invalid directed graph")
    parents={x:{a for a,b in graph if b==x} for x in nodes}
    ancestors={}
    waiting=set(nodes)
    while waiting:
        ready={x for x in waiting if parents[x]<=ancestors.keys()}
        if not ready:
            raise ValueError("feedback outside acyclic profile")
        for x in ready:
            ancestors[x]={x}.union(*(ancestors[a] for a in parents[x]))
        waiting-=ready
    return ancestors


def plan_hash(p):
    if (type(p) is not Plan or not all(_name(x) for x in (*_scope(p),p.basis))
            or not _names(p.nodes,1,16) or not _names(p.candidates,1,12)
            or not set(p.candidates)<=set(p.nodes) or not _int(p.max_active,0,3)
            or type(p.graphs) is not tuple or not 1<=len(p.graphs)<=32
            or type(p.blocks) is not tuple or not 1<=len(p.blocks)<=8
            or type(p.designs) is not tuple or not 1<=len(p.designs)<=64
            or p.nuisance_bound is not None and not _int(p.nuisance_bound,0,32)
            or not _int(p.expires) or not _int(p.freshness,1,86400)):
        raise ValueError("invalid bounded graph profile")
    for g in p.graphs:
        _ancestors(p.nodes,g)
    if len(set(tuple(sorted(g)) for g in p.graphs))!=len(p.graphs):
        raise ValueError("repeated graph")
    if any(type(b) is not tuple or len(b)!=3 or not _name(b[0]) or not _int(b[1]) or not _int(b[2])
           or not b[1]<b[2]<=p.expires for b in p.blocks):
        raise ValueError("invalid block windows")
    if len({b[0] for b in p.blocks})!=len(p.blocks):
        raise ValueError("duplicate block")
    windows=sorted((a,z) for _,a,z in p.blocks)
    if any(z>next_a for (_,z),(next_a,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping block times")
    blocks={b[0] for b in p.blocks}
    for d in p.designs:
        if (type(d) is not ReadDesign or not _name(d.id) or not _names(d.restored,1,len(p.candidates))
                or not set(d.restored)<=set(p.candidates) or not _name(d.endpoint) or not _name(d.block)
                or d.endpoint not in p.nodes or d.block not in blocks
                or not _int(d.loading,-16,16) or not _int(d.error,0,10**6)
                or not _int(d.direction,-1,1) or not _int(d.minimum_response,0,10**6)
                or d.maximum_response is not None and not _int(d.maximum_response,d.minimum_response,10**6)
                or (d.direction==0)!=(d.minimum_response==0) or not _int(d.cost,1,100)
                or type(d.cuts) is not tuple or len(d.cuts)>12
                or not all(_int(c,-10**8,10**8) for c in d.cuts)
                or tuple(sorted(set(d.cuts)))!=d.cuts):
            raise ValueError("invalid calibrated response profile")
    if len({d.id for d in p.designs})!=len(p.designs):
        raise ValueError("duplicate read design")
    return hashlib.sha256(json.dumps(asdict(p),sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def _range(d,reachable):
    if not reachable:
        return (0,0)
    top=d.maximum_response if d.maximum_response is not None else math.inf
    if d.direction==0:
        # Cancellation, sign ambiguity and arbitrarily weak effects retain zero.
        return (-top,top)
    if d.direction==1:
        return (d.minimum_response,top)
    return (-top,-d.minimum_response)


def _consistent_mask(d,band,signal,nuisance,mask):
    lo,hi=band
    a,z=signal
    remaining=0
    while mask:
        bit=mask & -mask
        mask^=bit
        nuisance_value=bit.bit_length()-1-nuisance
        shift=d.loading*nuisance_value
        if lo-d.error-shift<=z and hi+d.error-shift>=a:
            remaining|=bit
    return remaining


def project_graph_evidence(*,plan,pinned_plan_hash,responses,now,consumed_challenges,
                           authenticated_inputs,grounded_family,grounded_restoration,grounded_bounds,
                           budget=0,work_limit=2_000_000):
    """Project all feasible supports under a bounded finite graph/response model.

    Every world shares one unknown integer nuisance per matched block. For a
    local support A, named intervention S, and endpoint y, the restored contrast
    is zero when A∩S∩Anc_G(y) is empty. Otherwise it can be any value in an
    externally calibrated signed response band, or a symmetric (possibly
    unbounded) interval including zero when cancellation is unresolved. No
    additive path coefficients, faithfulness, or independence of readouts is
    inferred from positive evidence. Signal constraints are deliberately outer
    envelopes; actual correlated responses can occupy a stricter subset.
    """
    def reject(status):
        return Projection(status)
    if any(x is not True for x in (authenticated_inputs,grounded_family,grounded_restoration,grounded_bounds)):
        return reject("unsupported_external_evidence_contract")
    if type(consumed_challenges) is not frozenset or not _int(now) or not _int(budget,0,100) or not _int(work_limit,1,2_000_000):
        return reject("invalid_clock_ledger_or_budget")
    try:
        if plan_hash(plan)!=pinned_plan_hash:
            return reject("unbound_graph_or_experiment_profile")
    except (ValueError,TypeError):
        return reject("invalid_graph_or_experiment_profile")
    p=plan
    if p.nuisance_bound is None:
        return reject("unbounded_matched_nuisance")
    if _scope(p) in consumed_challenges:
        return reject("replayed_challenge")
    windows={b:(a,z) for b,a,z in p.blocks}
    block_index={b:i for i,b in enumerate(windows)}
    if now>p.expires or any(now-z>p.freshness or z>now for _,z in windows.values()):
        return reject("stale_or_future_matched_panel")
    if type(responses) is not tuple or len(responses)>len(p.designs):
        return reject("invalid_response_panel")
    lookup={d.id:d for d in p.designs}
    measured={}
    receipts=set()
    for r in responses:
        if (type(r) is not Response or r.scope!=_scope(p) or r.basis!=p.basis or not _name(r.receipt_id)
                or r.receipt_id in receipts or not _name(r.read_id) or r.read_id not in lookup or r.read_id in measured
                or not _int(r.lower,-10**9,10**9) or not _int(r.upper,-10**9,10**9) or r.lower>r.upper
                or not _int(r.captured) or not windows[lookup[r.read_id].block][0]<=r.captured<=windows[lookup[r.read_id].block][1]):
            return reject("scope_receipt_or_time_mismatch")
        measured[r.read_id]=(r.lower,r.upper)
        receipts.add(r.receipt_id)
    ancestors=[_ancestors(p.nodes,g) for g in p.graphs]
    supports=tuple(s for k in range(min(p.max_active,len(p.candidates))+1) for s in combinations(p.candidates,k))
    full=(1<<(2*p.nuisance_bound+1))-1
    worlds=[]
    visits=0
    def signal(g,s,d):
        return _range(d,bool(set(s).intersection(d.restored,ancestors[g][d.endpoint])))
    for g in range(len(p.graphs)):
        for s in supports:
            masks=[full]*len(windows)
            for key,band in measured.items():
                d=lookup[key]
                i=block_index[d.block]
                visits+=masks[i].bit_count()
                if visits>work_limit:
                    return reject("bounded_search_incomplete")
                masks[i]=_consistent_mask(d,band,signal(g,s,d),p.nuisance_bound,masks[i])
                if not masks[i]:
                    break
            else:
                worlds.append((g,s,tuple(masks)))
    if not worlds:
        return reject("inconsistent_matched_graph_model")
    labels=tuple(sorted({s for _,s,_ in worlds}))
    sets=[set(s) for s in labels]
    possible=set.union(*sets)
    forced=set.intersection(*sets)
    witnesses=[]
    for support in labels[:2]:
        g,s,masks=next(w for w in worlds if w[1]==support)
        witnesses.append(World(g,s,tuple((b,(mask&-mask).bit_length()-1-p.nuisance_bound)
                                         for b,mask in zip(windows,masks,strict=True))))
    # Prospective bin search does not buy or execute the read, and never uses
    # hidden actual observations. Every bin conditions the same block nuisance.
    best=(len(labels),float(len(labels)),0,"")
    if budget:
        for d in p.designs:
            if d.id in measured or d.cost>budget or not d.cuts:
                continue
            endpoints=(-math.inf,*d.cuts,math.inf)
            sizes=[]
            for lo,hi in zip(endpoints[:-1],endpoints[1:],strict=True):
                band=(lo+1,hi)
                survivors=set()
                for g,s,masks in worlds:
                    mask=masks[block_index[d.block]]
                    visits+=mask.bit_count()
                    if visits>work_limit:
                        # Retain independently completed support projection;
                        # an unfinished recommendation must be withheld.
                        return Projection("model_conditional_complete" if len(labels)==1 else "model_conditional_partial",
                              labels,tuple(x for x in p.candidates if x in possible),
                              tuple(x for x in p.candidates if x in forced),tuple(x for x in p.candidates if x not in possible),
                              tuple(sorted({g for g,_,_ in worlds})),tuple(witnesses))
                    if _consistent_mask(d,band,signal(g,s,d),p.nuisance_bound,mask):
                        survivors.add(s)
                if survivors:
                    sizes.append(len(survivors))
            if sizes:
                best=min(best,(max(sizes),sum(sizes)/len(sizes),d.cost,d.id))
    return Projection("model_conditional_complete" if len(labels)==1 else "model_conditional_partial",
                      labels,tuple(x for x in p.candidates if x in possible),tuple(x for x in p.candidates if x in forced),
                      tuple(x for x in p.candidates if x not in possible),tuple(sorted({g for g,_,_ in worlds})),
                      tuple(witnesses),best[3] or None,best[0] if best[3] else None)
