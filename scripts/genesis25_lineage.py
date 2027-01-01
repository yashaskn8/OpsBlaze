"""Offline partial identification conditional on independently grounded provenance.

Distinct signatures/principals do not imply independent failure domains. This
module receives pre-authenticated measurements from the caller; it does no
signature verification, live collection, replay persistence or causal certification.
"""
from dataclasses import asdict, dataclass
from itertools import combinations, product
import hashlib
import json


def _name(v):
    return type(v) is str and 0<len(v)<=96 and v.isascii() and all(c.isalnum() or c in "-_.:" for c in v)


def _int(v,lo=0,hi=10**12):
    return type(v) is int and lo<=v<=hi


def _digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True,slots=True)
class Node:
    id: str
    upstream: tuple[str,...]


@dataclass(frozen=True,slots=True)
class Lineage:
    tenant: str
    experiment: str
    epoch: str
    challenge: str
    basis: str
    sites: tuple[str,...]
    blocks: tuple[tuple[str,int,int],...]
    observers: tuple[str,...]
    graph: tuple[Node,...]
    max_fault_groups: int
    bias_bound: int | None
    blind_bound: int | None
    observed_residual_bound: int
    minimum_effect: int
    expires: int
    freshness: int


@dataclass(frozen=True,slots=True)
class Observation:
    scope: tuple[str,str,str,str]
    observer: str
    site: str
    block: str
    basis: str
    id: str
    captured: int
    lower: int | None
    upper: int | None


@dataclass(frozen=True,slots=True)
class Target:
    scope: tuple[str,str,str,str]
    site: str
    block: str
    basis: str
    id: str
    captured: int
    lower: int
    upper: int


@dataclass(frozen=True,slots=True)
class Projection:
    status: str
    forced: tuple[str,...]=()
    possible: tuple[str,...]=()
    absent: tuple[str,...]=()
    groups: tuple[tuple[str,...],...]=()
    compatible_subsets: int=0
    causal_certified: bool=False


def _scope(p):
    return p.tenant,p.experiment,p.epoch,p.challenge


def _names(xs,lo,hi):
    return type(xs) is tuple and lo<=len(xs)<=hi and all(_name(x) for x in xs) and len(set(xs))==len(xs)


def source_groups(graph,observers):
    """Connected components under shared transitive failure ancestry.

    A path of overlapping dependencies joins observers even if two endpoints
    share no direct ancestor. Conservative: one compromised group may corrupt
    all its downstream members. Independence needs external physical grounding.
    """
    if (type(graph) is not tuple or not 1<=len(graph)<=64 or not _names(observers,1,16)
            or any(type(v) is not Node or not _name(v.id) or not _names(v.upstream,0,16) for v in graph)
            or len({v.id for v in graph})!=len(graph)):
        raise ValueError("invalid provenance graph")
    edges={v.id:v.upstream for v in graph}
    if any(x not in edges or x==v for v,parents in edges.items() for x in parents):
        raise ValueError("missing or contradictory ancestor")
    if any(o not in edges or not edges[o] for o in observers):
        raise ValueError("untraced observer")
    ancestors={}
    pending=set(edges)
    while pending:
        ready={x for x in pending if all(p in ancestors for p in edges[x])}
        if not ready:
            raise ValueError("cyclic provenance")
        for x in ready:
            ancestors[x]={x}.union(*(ancestors[p] for p in edges[x]))
        pending-=ready
    groups=[]
    while remaining:=set(observers)-set().union(*groups):
        group={min(remaining)}
        while True:
            connected=group|{x for x in remaining if any(ancestors[x]&ancestors[y] for y in group)}
            if connected==group:
                break
            group=connected
        groups.append(group)
    return tuple(sorted(tuple(sorted(g)) for g in groups))


def lineage_hash(p):
    if (type(p) is not Lineage or not all(_name(x) for x in (*_scope(p),p.basis))
            or not _names(p.sites,1,12) or not _names(p.observers,3,12)
            or type(p.blocks) is not tuple or not 2<=len(p.blocks)<=8
            or not _int(p.max_fault_groups,0,2) or not _int(p.observed_residual_bound,0,10**6)
            or not _int(p.minimum_effect,1,10**6) or not _int(p.expires)
            or not _int(p.freshness,1,24*3600)
            or any(v is not None and not _int(v,0,12) for v in (p.bias_bound,p.blind_bound))):
        raise ValueError("invalid lineage profile")
    if any(type(b) is not tuple or len(b)!=3 or not _name(b[0])
           or not _int(b[1]) or not _int(b[2]) or not b[1]<b[2]<=p.expires for b in p.blocks):
        raise ValueError("invalid block windows")
    if len({b[0] for b in p.blocks})!=len(p.blocks):
        raise ValueError("duplicate block")
    windows=sorted((a,z) for _,a,z in p.blocks)
    if any(z>next_a for (_,z),(next_a,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping block times")
    source_groups(p.graph,p.observers)
    return _digest(asdict(p))


def project_lineage(*,lineage,pinned_lineage_hash,observations,targets,now,consumed,
                    authenticated_inputs,grounded_provenance,grounded_bias,exact=True,state_limit=100000):
    """Enumerate all retained groups and all shared calibration biases.

    The externally grounded model is d[s,b]=theta[s]+physical_residual[s,b].
    A reported interval contains physical_residual + one persistent group offset,
    after expansion by the independently bounded blind spot. Distinct groups
    may have different biases; descendants of one connected component share
    that bias. At most f entire groups may be arbitrary in all their observations.
    exact=False forgets shared bias by widening each interval, a conservative
    superset. These are conditional propositions, not observed causal roots.
    """
    def reject(reason,groups=()):
        return Projection(reason,groups=groups)
    if authenticated_inputs is not True or grounded_provenance is not True or grounded_bias is not True:
        return reject("unsupported_external_provenance_or_calibration")
    if type(exact) is not bool or not _int(now) or not _int(state_limit,1,100000) or type(consumed) is not frozenset:
        return reject("invalid_trusted_inputs")
    try:
        if lineage_hash(lineage)!=pinned_lineage_hash:
            return reject("unbound_provenance_graph")
    except (TypeError,ValueError):
        return reject("invalid_provenance_graph")
    p=lineage
    groups=source_groups(p.graph,p.observers)
    k=len(groups)
    if p.bias_bound is None or p.blind_bound is None:
        return reject("uncalibrated_shared_offset_or_blind_spot",groups)
    if k<=2*p.max_fault_groups:
        return reject("insufficient_independent_failure_groups",groups)
    if _scope(p) in consumed:
        return reject("replayed_challenge",groups)
    windows={b:(start,end) for b,start,end in p.blocks}
    if now>p.expires or any(now-end>p.freshness or end>now for _,_,end in p.blocks):
        return reject("stale_or_future_experiment",groups)
    if (type(observations) is not tuple or len(observations)!=len(p.observers)*len(p.sites)*len(windows)
            or not all(type(row) is Observation for row in observations)
            or type(targets) is not tuple or len(targets)!=len(p.sites)*len(windows)
            or not all(type(row) is Target for row in targets)):
        return reject("incomplete_or_oversized_panel",groups)
    cells=tuple((s,b) for s in p.sites for b in windows)
    valid=set(cells)
    ids=set()
    reports={}
    target_ranges={}
    for row in (*observations,*targets):
        if (type(row) not in (Observation,Target) or row.scope!=_scope(p) or row.basis!=p.basis
                or (row.site,row.block) not in valid or not _name(row.id) or row.id in ids
                or not _int(row.captured) or not windows[row.block][0]<=row.captured<=windows[row.block][1]):
            return reject("scope_identity_or_time",groups)
        ids.add(row.id)
        cell=(row.site,row.block)
        if type(row) is Target:
            if cell in target_ranges or not _int(row.lower,-10**9,10**9) or not _int(row.upper,-10**9,10**9) or row.lower>row.upper:
                return reject("invalid_target_panel",groups)
            target_ranges[cell]=row.lower,row.upper
        else:
            key=(row.observer,*cell)
            if row.observer not in p.observers or key in reports:
                return reject("reused_or_unenrolled_observer",groups)
            if row.lower is None and row.upper is None:
                reports[key]=None
            elif not _int(row.lower,-10**9,10**9) or not _int(row.upper,-10**9,10**9) or row.lower>row.upper:
                return reject("invalid_observer_band",groups)
            else:
                reports[key]=(row.lower-p.blind_bound,row.upper+p.blind_bound)

    # Intersect descendants first: within a group one common offset cancels in
    # pairwise disagreement. An incompatible group cannot be honest under this model.
    envelopes=[]
    incompatible=set()
    for i,group in enumerate(groups):
        observed={}
        for cell in cells:
            known=[reports[(x,*cell)] for x in group if reports[(x,*cell)] is not None]
            band=(max(x[0] for x in known),min(x[1] for x in known)) if known else None
            if band is not None and band[0]>band[1]:
                incompatible.add(i)
            observed[cell]=band
        envelopes.append(observed)

    visits=0
    viable=0
    all_forced=None
    all_possible=set()
    cap=p.observed_residual_bound
    floor=p.minimum_effect
    for subset in combinations(range(k),k-p.max_fault_groups):
        if incompatible.intersection(subset):
            continue
        # Unknown reports cannot serve as an extra measurement. A surviving
        # plausible honest subset without any observed cell is insufficient.
        if any(all(envelopes[i][cell] is None for i in subset) for cell in cells):
            return reject("viable_group_subset_has_unknown_quantity",groups)
        biases=product(range(-p.bias_bound,p.bias_bound+1),repeat=len(subset)) if exact else (tuple(0 for _ in subset),)
        subset_viable=False
        for offsets in biases:
            visits+=1
            if visits>state_limit:
                return reject("group_projection_incomplete",groups)
            physical={}
            for cell in cells:
                estimates=[]
                for i,offset in zip(subset,offsets,strict=True):
                    band=envelopes[i][cell]
                    if band is not None:
                        lo,hi=band
                        estimates.append((lo-offset,hi-offset) if exact else (lo-p.bias_bound,hi+p.bias_bound))
                physical[cell]=(max(x[0] for x in estimates),min(x[1] for x in estimates))
            if any(lo>hi for lo,hi in physical.values()):
                continue
            if any(lo < -cap or hi > cap for lo,hi in physical.values()):
                return reject("viable_world_outside_conditional_model",groups)
            effects={}
            for s in p.sites:
                lows=[]; highs=[]
                for b in windows:
                    d_lo,d_hi=target_ranges[s,b]; a,z=physical[s,b]
                    lows.append(d_lo-z); highs.append(d_hi-a)
                effects[s]=max(lows),min(highs)
            def domain(band):
                a,z=band
                return a<=0<=z,a<=-floor or z>=floor
            # A bias assignment inconsistent with the constant separated-effect
            # model is excluded from that explicitly conditional model, never
            # interpreted as proof of external mechanism validity.
            if any(lo>hi or not any(domain((lo,hi))) for lo,hi in effects.values()):
                continue
            subset_viable=True
            forced={s for s in p.sites if not domain(effects[s])[0]}
            possible={s for s in p.sites if domain(effects[s])[1]}
            all_forced=forced if all_forced is None else all_forced&forced
            all_possible.update(possible)
        if subset_viable:
            viable+=1
    if all_forced is None:
        return reject("no_compatible_conditional_world",groups)
    return Projection("model_conditional_complete" if all_forced==all_possible else "model_conditional_partial",
                      tuple(s for s in p.sites if s in all_forced),tuple(s for s in p.sites if s in all_possible),
                      tuple(s for s in p.sites if s not in all_possible),groups,viable,False)
