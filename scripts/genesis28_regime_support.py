"""Offline finite DAG structural-response support projection.

A prevalidated graph family and externally calibrated discrete parameter grids
are supplied; the same edge gains and persistent local shifts apply across all
matched restoration regimes. This is conditional identification, not evidence
that linearity, graph coverage, physical isolation or the discrete grid holds.
No live interventions, external I/O, or causal certifications.
"""
from dataclasses import asdict, dataclass
from itertools import combinations, product
import hashlib
import json


def _name(v):
    return type(v) is str and 0<len(v)<=96 and v.isascii() and all(c.isalnum() or c in "-_.:" for c in v)


def _int(v,lo=0,hi=10**12):
    return type(v) is int and lo<=v<=hi


def _names(seq,lo,hi):
    return type(seq) is tuple and lo<=len(seq)<=hi and all(_name(x) for x in seq) and len(set(seq))==len(seq)


@dataclass(frozen=True,slots=True)
class Channel:
    node: str
    error: int
    loading: int


@dataclass(frozen=True,slots=True)
class Regime:
    id: str
    restored: tuple[str,...]
    start: int
    end: int
    nuisance_bound: int | None
    channels: tuple[Channel,...]


@dataclass(frozen=True,slots=True)
class Model:
    tenant: str
    experiment: str
    epoch: str
    challenge: str
    basis: str
    nodes: tuple[str,...]
    graphs: tuple[tuple[tuple[str,str],...],...]
    candidates: tuple[str,...]
    gains: tuple[int,...]
    strengths: tuple[int,...]
    max_active: int
    regimes: tuple[Regime,...]
    expires: int
    freshness: int


@dataclass(frozen=True,slots=True)
class Readout:
    scope: tuple[str,str,str,str]
    basis: str
    regime: str
    node: str
    receipt_id: str
    captured: int
    lower: int
    upper: int


@dataclass(frozen=True,slots=True)
class Witness:
    graph: int
    support: tuple[str,...]
    gains: tuple[int,...]
    shifts: tuple[tuple[str,int],...]
    nuisance: tuple[tuple[str,int],...]


@dataclass(frozen=True,slots=True)
class Projection:
    status: str
    supports: tuple[tuple[str,...],...]=()
    independent_regime_supports: tuple[tuple[str,...],...]=()
    forced: tuple[str,...]=()
    possible: tuple[str,...]=()
    absent: tuple[str,...]=()
    graph_ids: tuple[int,...]=()
    independent_graph_ids: tuple[int,...]=()
    witnesses: tuple[Witness,...]=()
    assignments_examined: int=0
    causal_certified: bool=False


def _scope(m):
    return m.tenant,m.experiment,m.epoch,m.challenge


def _topological(nodes,graph):
    if (type(graph) is not tuple or len(graph)>10 or any(type(edge) is not tuple or len(edge)!=2
            or edge[0] not in nodes or edge[1] not in nodes or edge[0]==edge[1] for edge in graph)
            or len(set(graph))!=len(graph)):
        raise ValueError("invalid bounded DAG")
    parents={v:tuple((u,i) for i,(u,z) in enumerate(graph) if z==v) for v in nodes}
    waiting=set(nodes)
    order=[]
    while waiting:
        ready=sorted(v for v in waiting if all(u in order for u,_ in parents[v]))
        if not ready:
            raise ValueError("cyclic structural model")
        order.extend(ready)
        waiting.difference_update(ready)
    return order,parents


def model_hash(m):
    if (type(m) is not Model or not all(_name(x) for x in (*_scope(m),m.basis))
            or not _names(m.nodes,1,8) or not _names(m.candidates,1,6)
            or not set(m.candidates)<=set(m.nodes) or not _int(m.max_active,0,3)
            or type(m.graphs) is not tuple or not 1<=len(m.graphs)<=8
            or type(m.regimes) is not tuple or not 1<=len(m.regimes)<=8
            or not _int(m.expires) or not _int(m.freshness,1,86400)):
        raise ValueError("invalid structural profile")
    for grid in (m.gains,m.strengths):
        if (type(grid) is not tuple or not 1<=len(grid)<=6
                or any(not _int(v,-8,8) or not v for v in grid) or len(set(grid))!=len(grid)):
            raise ValueError("finite calibrated signed nonzero grids required")
    for graph in m.graphs:
        _topological(m.nodes,graph)
    if len({tuple(sorted(g)) for g in m.graphs})!=len(m.graphs):
        raise ValueError("duplicate graph")
    for r in m.regimes:
        if (type(r) is not Regime or not _name(r.id) or not _names(r.restored,0,len(m.candidates))
                or not set(r.restored)<=set(m.candidates) or not _int(r.start)
                or not _int(r.end) or not r.start<r.end<=m.expires
                or r.nuisance_bound is not None and not _int(r.nuisance_bound,0,32)
                or type(r.channels) is not tuple or not 1<=len(r.channels)<=len(m.nodes)):
            raise ValueError("invalid regime")
        if (any(type(c) is not Channel or not _name(c.node) or c.node not in m.nodes
                or not _int(c.error,0,10**6) or not _int(c.loading,-16,16) for c in r.channels)
                or len({c.node for c in r.channels})!=len(r.channels)):
            raise ValueError("invalid or duplicate regime channel")
    if len({r.id for r in m.regimes})!=len(m.regimes):
        raise ValueError("duplicate regime")
    windows=sorted((r.start,r.end) for r in m.regimes)
    if any(z>a2 for (_,z),(a2,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping regime windows")
    return hashlib.sha256(json.dumps(asdict(m),sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def _nuisance_interval(r,observations,response):
    """Exact integral intersection; each matched regime shares one nuisance."""
    lo,hi=-r.nuisance_bound,r.nuisance_bound
    for c,reading in observations:
        a,z=reading.lower-c.error-response[c.node],reading.upper+c.error-response[c.node]
        if c.loading==0:
            if not a<=0<=z:
                return None
            continue
        loading=c.loading
        if loading<0:
            a,z,loading=-z,-a,-loading
        lo=max(lo,-((-a)//loading));hi=min(hi,z//loading)
        if lo>hi:
            return None
    return lo,hi


def project_regimes(*,model,pinned_model_hash,readouts,now,consumed_challenges,
                    authenticated_inputs,grounded_family,grounded_mechanisms,grounded_grids,
                    assignment_limit=150_000):
    """Exact integer finite-world inference and a matched relaxed comparator.

    Each regime restores an explicitly named subset of persistent local shifts.
    In one shared structural world, contrast[v] = restored_shift[v] plus the
    sum of parent gain times parent contrast (acyclic, linear, stable gains).
    Observations share one independently bounded nuisance integer within each
    regime; nuisance can vary between regimes. All hypotheses are evaluated.

    The strong equal-information comparator keeps the same graph and local
    support, but permits individually feasible edge gains and nonzero shift
    magnitudes to vary between regimes. It is an exact superset of the joint
    model, not a weaker point-score heuristic. A support unique in the joint
    model may still be ambiguous over graphs. No actual source authenticity,
    intervention fidelity, grid completeness or linearity follows from fitting.
    """
    def reject(status):
        return Projection(status)
    if any(v is not True for v in (authenticated_inputs,grounded_family,grounded_mechanisms,grounded_grids)):
        return reject("unsupported_external_structural_contract")
    if type(consumed_challenges) is not frozenset or not _int(now) or not _int(assignment_limit,1,150_000):
        return reject("invalid_trusted_inputs")
    try:
        if model_hash(model)!=pinned_model_hash:
            return reject("structural_profile_not_pinned")
    except (TypeError,ValueError):
        return reject("invalid_structural_profile")
    m=model
    if _scope(m) in consumed_challenges:
        return reject("replayed_challenge")
    if any(r.nuisance_bound is None for r in m.regimes):
        return reject("unbounded_regime_nuisance")
    if now>m.expires or any(now-r.end>m.freshness or r.end>now for r in m.regimes):
        return reject("stale_or_future_regimes")
    preapproved={(r.id,c.node):(r,c) for r in m.regimes for c in r.channels}
    if type(readouts) is not tuple or len(readouts)>len(preapproved):
        return reject("invalid_readout_panel")
    observations={r.id:[] for r in m.regimes}
    seen=set();ids=set()
    for reading in readouts:
        if (type(reading) is not Readout or reading.scope!=_scope(m) or reading.basis!=m.basis
                or not _name(reading.regime) or not _name(reading.node) or not _name(reading.receipt_id)
                or reading.receipt_id in ids or (reading.regime,reading.node) not in preapproved
                or (reading.regime,reading.node) in seen or not _int(reading.captured)
                or not _int(reading.lower,-10**9,10**9) or not _int(reading.upper,-10**9,10**9)
                or reading.lower>reading.upper):
            return reject("readout_scope_identity_or_value")
        r,c=preapproved[reading.regime,reading.node]
        if not r.start<=reading.captured<=r.end:
            return reject("readout_outside_regime_window")
        seen.add((reading.regime,reading.node));ids.add(reading.receipt_id)
        observations[r.id].append((c,reading))

    supports=tuple(s for k in range(min(m.max_active,len(m.candidates))+1) for s in combinations(m.candidates,k))
    total=sum(len(m.gains)**len(g)*sum(len(m.strengths)**len(s) for s in supports) for g in m.graphs)
    if total>assignment_limit:
        return reject("structural_assignments_incomplete")
    joint={}
    loose=set()
    witnesses={}
    examined=0
    full_mask=(1<<len(m.regimes))-1
    prepared=[(r,tuple(observations[r.id]),set(r.restored)) for r in m.regimes]
    for g,graph in enumerate(m.graphs):
        order,parents=_topological(m.nodes,graph)
        for s in supports:
            loose_mask=0
            for values in product(m.strengths,repeat=len(s)):
                shifts=dict(zip(s,values,strict=True))
                for gains in product(m.gains,repeat=len(graph)):
                    examined+=1
                    feasible_mask=0
                    nuisance=[]
                    for i,(r,obs,restored) in enumerate(prepared):
                        response={}
                        for v in order:
                            response[v]=(shifts.get(v,0) if v in restored else 0)+sum(gains[k]*response[u] for u,k in parents[v])
                        interval=_nuisance_interval(r,obs,response)
                        if interval is not None:
                            feasible_mask|=1<<i
                            nuisance.append((r.id,interval[0]))
                    loose_mask|=feasible_mask
                    if feasible_mask==full_mask:
                        joint.setdefault(s,set()).add(g)
                        witnesses.setdefault(s,Witness(g,s,gains,tuple(shifts.items()),tuple(nuisance)))
            if loose_mask==full_mask:
                loose.add((g,s))
    relaxed=tuple(sorted({s for _,s in loose}))
    relaxed_graphs=tuple(sorted({g for g,_ in loose}))
    labels=tuple(sorted(joint))
    if not labels:
        # Independent per-regime admissibility does not repair a contradicted
        # shared structural model; keep the failed contrast visible.
        return Projection("inconsistent_shared_structural_model",independent_regime_supports=relaxed,
                          independent_graph_ids=relaxed_graphs,assignments_examined=examined)
    sets=[set(s) for s in labels]; possible=set.union(*sets); forced=set.intersection(*sets)
    return Projection("model_conditional_complete" if len(labels)==1 else "model_conditional_partial",
                      labels,relaxed,tuple(s for s in m.candidates if s in forced),
                      tuple(s for s in m.candidates if s in possible),
                      tuple(s for s in m.candidates if s not in possible),
                      tuple(sorted(set().union(*joint.values()))),relaxed_graphs,
                      tuple(witnesses[s] for s in labels[:2]),examined,False)
