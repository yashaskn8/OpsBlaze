"""Known calibrated stimulus contrasts plus local restoration observations.

Separate research-only extension. Independently supplied known input vectors
excite pathways even when no active local fault uses them. No live stimulus,
automatic intervention, source authentication, or causal certification.
"""
from dataclasses import asdict, dataclass
from itertools import combinations, product
import hashlib
import json

from .genesis28_regime_support import (
    Channel, Model, Projection, Readout, Witness, _int, _name, _nuisance_interval,
    _scope, _topological, model_hash,
)


@dataclass(frozen=True,slots=True)
class Stimulus:
    id: str
    inputs: tuple[tuple[str,int],...]
    start: int
    end: int
    nuisance_bound: int | None
    channels: tuple[Channel,...]


@dataclass(frozen=True,slots=True)
class CalibratedPlan:
    restoration: Model
    stimuli: tuple[Stimulus,...]


def calibrated_hash(plan):
    if type(plan) is not CalibratedPlan or type(plan.stimuli) is not tuple or not 1<=len(plan.stimuli)<=8:
        raise ValueError("invalid stimulus profile")
    m=plan.restoration
    model_hash(m)
    ids={r.id for r in m.regimes}
    for r in plan.stimuli:
        if (type(r) is not Stimulus or not _name(r.id) or r.id in ids
                or not _int(r.start) or not _int(r.end) or not r.start<r.end<=m.expires
                or r.nuisance_bound is not None and not _int(r.nuisance_bound,0,32)
                or type(r.inputs) is not tuple or not 1<=len(r.inputs)<=len(m.nodes)
                or any(type(pair) is not tuple or len(pair)!=2 or not _name(pair[0]) or pair[0] not in m.nodes
                       or not _int(pair[1],-8,8) or pair[1]==0 for pair in r.inputs)
                or len({v for v,_ in r.inputs})!=len(r.inputs)
                or type(r.channels) is not tuple or not 1<=len(r.channels)<=len(m.nodes)
                or any(type(c) is not Channel or not _name(c.node) or c.node not in m.nodes
                       or not _int(c.error,0,10**6) or not _int(c.loading,-16,16) for c in r.channels)
                or len({c.node for c in r.channels})!=len(r.channels)):
            raise ValueError("invalid known stimulus regime")
        ids.add(r.id)
    windows=sorted((r.start,r.end) for r in (*m.regimes,*plan.stimuli))
    if any(z>next_a for (_,z),(next_a,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping observed regime windows")
    return hashlib.sha256(json.dumps(asdict(plan),sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def project_stimuli(*,plan,pinned_plan_hash,readouts,now,consumed_challenges,
                    authenticated_inputs,grounded_family,grounded_mechanisms,grounded_grids,grounded_stimuli,
                    assignment_limit=150_000):
    """Condition on an explicit known exogenous calibration input per stimulus.

    Restoration contrasts and stimulus contrasts must share the SAME finite
    graph and edge gains in the joint model. Only restoration regimes additionally
    share the unknown persistent local shifts. Stimuli are known independent
    inputs, not selected from fault labels. The matched comparator fixes graph
    and support but permits independently re-fitting all structural parameters
    per calibration/restoration regime. Report both support and graph projection.
    No gain is inferred merely by proving cryptographic input custody.
    """
    def reject(status):
        return Projection(status)
    if grounded_stimuli is not True:
        return reject("unsupported_known_stimulus_contract")
    if any(v is not True for v in (authenticated_inputs,grounded_family,grounded_mechanisms,grounded_grids)):
        return reject("unsupported_external_structural_contract")
    if not _int(now) or not _int(assignment_limit,1,150_000) or type(consumed_challenges) is not frozenset:
        return reject("invalid_trusted_inputs")
    try:
        if calibrated_hash(plan)!=pinned_plan_hash:
            return reject("unbound_stimulus_profile")
    except (TypeError,ValueError):
        return reject("invalid_stimulus_profile")
    m=plan.restoration
    if _scope(m) in consumed_challenges:
        return reject("replayed_challenge")
    if any(r.nuisance_bound is None for r in (*m.regimes,*plan.stimuli)):
        return reject("unbounded_regime_nuisance")
    if now>m.expires or any(now-r.end>m.freshness or r.end>now for r in (*m.regimes,*plan.stimuli)):
        return reject("stale_or_future_regimes")
    all_regimes=(*m.regimes,*plan.stimuli)
    allowed={(r.id,c.node):(r,c) for r in all_regimes for c in r.channels}
    if type(readouts) is not tuple or len(readouts)>len(allowed):
        return reject("invalid_readout_panel")
    grouped={r.id:[] for r in all_regimes}
    seen=set();ids=set()
    for row in readouts:
        if (type(row) is not Readout or row.scope!=_scope(m) or row.basis!=m.basis
                or not _name(row.regime) or not _name(row.node) or not _name(row.receipt_id)
                or row.receipt_id in ids or (row.regime,row.node) not in allowed
                or (row.regime,row.node) in seen or not _int(row.lower,-10**9,10**9)
                or not _int(row.upper,-10**9,10**9) or row.lower>row.upper or not _int(row.captured)):
            return reject("readout_scope_identity_or_value")
        r,c=allowed[row.regime,row.node]
        if not r.start<=row.captured<=r.end:
            return reject("readout_outside_regime_window")
        ids.add(row.receipt_id);seen.add((row.regime,row.node));grouped[r.id].append((c,row))
    if any(not grouped[r.id] for r in plan.stimuli):
        return reject("unobserved_known_stimulus")
    supports=tuple(s for k in range(min(m.max_active,len(m.candidates))+1) for s in combinations(m.candidates,k))
    total=sum(len(m.gains)**len(g)*sum(len(m.strengths)**len(s) for s in supports) for g in m.graphs)
    if total>assignment_limit:
        return reject("structural_assignments_incomplete")

    def propagate(order,parents,gains,inputs):
        values={}
        for v in order:
            values[v]=inputs.get(v,0)+sum(gains[i]*values[u] for u,i in parents[v])
        return values

    full_mask=(1<<len(all_regimes))-1
    offset=len(m.regimes)
    joint={}; loose=set(); witnesses={}; examined=0
    for g,graph in enumerate(m.graphs):
        order,parents=_topological(m.nodes,graph)
        # Calibration regimes are independent of the hypothesized active local
        # support. Calculate each gain assignment's calibration mask once.
        calibrated=[]
        for gains in product(m.gains,repeat=len(graph)):
            mask=0; nuisance=[]
            for i,r in enumerate(plan.stimuli,start=offset):
                response=propagate(order,parents,gains,dict(r.inputs))
                interval=_nuisance_interval(r,grouped[r.id],response)
                if interval is not None:
                    mask|=1<<i
                    nuisance.append((r.id,interval[0]))
            calibrated.append((gains,mask,tuple(nuisance)))
        for s in supports:
            relaxed=0
            for values in product(m.strengths,repeat=len(s)):
                shifts=dict(zip(s,values,strict=True))
                for gains,mask,known_nuisance in calibrated:
                    examined+=1
                    fit_mask=mask
                    nuisance=list(known_nuisance)
                    for i,r in enumerate(m.regimes):
                        inputs={v:a for v,a in shifts.items() if v in r.restored}
                        response=propagate(order,parents,gains,inputs)
                        interval=_nuisance_interval(r,grouped[r.id],response)
                        if interval is not None:
                            fit_mask|=1<<i
                            nuisance.append((r.id,interval[0]))
                    relaxed|=fit_mask
                    if fit_mask==full_mask:
                        joint.setdefault(s,set()).add(g)
                        witnesses.setdefault(s,Witness(g,s,gains,tuple(shifts.items()),tuple(nuisance)))
            if relaxed==full_mask:
                loose.add((g,s))
    independent=tuple(sorted({s for _,s in loose}))
    independent_graphs=tuple(sorted({g for g,_ in loose}))
    labels=tuple(sorted(joint))
    if not labels:
        return Projection("inconsistent_shared_structural_model",independent_regime_supports=independent,
                          independent_graph_ids=independent_graphs,assignments_examined=examined)
    sets=[set(s) for s in labels]; possible=set.union(*sets); forced=set.intersection(*sets)
    return Projection("model_conditional_complete" if len(labels)==1 else "model_conditional_partial",
                      labels,independent,tuple(v for v in m.candidates if v in forced),
                      tuple(v for v in m.candidates if v in possible),tuple(v for v in m.candidates if v not in possible),
                      tuple(sorted(set().union(*joint.values()))),independent_graphs,
                      tuple(witnesses[s] for s in labels[:2]),examined,False)
