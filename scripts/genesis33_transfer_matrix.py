"""Full-rank calibrated transfer-panel research; no actions or certifications.

The independently measured delivered stimulus matrix U and bounded response
matrix Y obey Y=(I-B)^-1 U for one persistent acyclic linear mechanism B.
Exact rational reconstruction or necessary row-wise interval pruning precedes
full finite-world replay. All physical and instrument contracts are external.
"""
from dataclasses import asdict,dataclass
from fractions import Fraction
import hashlib
from itertools import product
import json

from .genesis26_graph_evidence import _ancestors,_int,_name
from .genesis28_regime_support import _topological


@dataclass(frozen=True,slots=True)
class TransferPlan:
    scope: tuple[str,str,str,str]
    basis: str
    nodes: tuple[str,...]
    graphs: tuple[tuple[tuple[str,str],...],...]
    gains: tuple[int,...]
    stimuli: tuple[tuple[int,...],...]
    windows: tuple[tuple[int,int],...]
    expires: int
    freshness: int


@dataclass(frozen=True,slots=True)
class TransferObservation:
    scope: tuple[str,str,str,str]
    basis: str
    regime: int
    receipt_id: str
    captured: int
    inputs: tuple[tuple[int,int],...]
    outputs: tuple[tuple[int,int],...]


@dataclass(frozen=True,slots=True)
class Projection:
    status: str
    graph_ids: tuple[int,...]=()
    assignments: tuple[tuple[int,tuple[int,...]],...]=()
    assignments_examined: int=0
    assignment_space: int=0
    exact_reconstruction: bool=False
    input_reads: int=0
    output_contrasts: int=0
    causal_certified: bool=False


def _inverse(matrix):
    n=len(matrix)
    a=[[Fraction(x) for x in row]+[Fraction(i==j) for j in range(n)] for i,row in enumerate(matrix)]
    for j in range(n):
        pivot=next((i for i in range(j,n) if a[i][j]),None)
        if pivot is None:
            return None
        a[j],a[pivot]=a[pivot],a[j]
        divisor=a[j][j]
        a[j]=[x/divisor for x in a[j]]
        for i in range(n):
            if i!=j and a[i][j]:
                multiplier=a[i][j]
                a[i]=[x-multiplier*y for x,y in zip(a[i],a[j],strict=True)]
    return tuple(tuple(row[n:]) for row in a)


def _transpose(columns):
    return tuple(zip(*columns,strict=True))


def transfer_hash(p):
    if (type(p) is not TransferPlan or type(p.scope) is not tuple or len(p.scope)!=4
            or not all(_name(s) for s in (*p.scope,p.basis))
            or type(p.nodes) is not tuple or not 2<=len(p.nodes)<=6
            or not all(_name(v) for v in p.nodes) or len(set(p.nodes))!=len(p.nodes)
            or type(p.graphs) is not tuple or not 1<=len(p.graphs)<=128
            or type(p.gains) is not tuple or not 1<=len(p.gains)<=4
            or any(not _int(x,-8,8) or x==0 for x in p.gains) or len(set(p.gains))!=len(p.gains)
            or not _int(p.expires) or not _int(p.freshness,1,86400)):
        raise ValueError("invalid calibrated transfer profile")
    n=len(p.nodes)
    for g in p.graphs:
        _ancestors(p.nodes,g)
        if len(g)>12:
            raise ValueError("outside bounded family")
    if len({tuple(sorted(g)) for g in p.graphs})!=len(p.graphs):
        raise ValueError("duplicate candidate graph")
    if (type(p.stimuli) is not tuple or len(p.stimuli)!=n
            or any(type(c) is not tuple or len(c)!=n or any(not _int(x,-8,8) for x in c) for c in p.stimuli)
            or _inverse(_transpose(p.stimuli)) is None):
        raise ValueError("full-rank bounded known input basis required")
    if (type(p.windows) is not tuple or len(p.windows)!=n
            or any(type(w) is not tuple or len(w)!=2 or not _int(w[0]) or not _int(w[1])
                   or not w[0]<w[1]<=p.expires for w in p.windows)):
        raise ValueError("invalid measured calibration windows")
    windows=sorted(p.windows)
    if any(z>next_a for (_,z),(next_a,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping measured calibration windows")
    return hashlib.sha256(json.dumps(asdict(p),sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def _bands(v,n):
    return (type(v) is tuple and len(v)==n and all(type(b) is tuple and len(b)==2
            and _int(b[0],-10**9,10**9) and _int(b[1],-10**9,10**9) and b[0]<=b[1] for b in v))


def _replay(p,g,weights,bounds):
    order,parents=_topological(p.nodes,g)
    index={v:i for i,v in enumerate(p.nodes)}
    for regime,u in enumerate(p.stimuli):
        value={}
        for v in order:
            i=index[v]
            value[v]=u[i]+sum(weights[k]*value[a] for a,k in parents[v])
            lo,hi=bounds[regime][i]
            if not lo<=value[v]<=hi:
                return False
    return True


def evaluate_transfer(*,plan,pinned_hash,observations,now,consumed_challenges,
                      authenticated_inputs,grounded_family,grounded_mechanisms,grounded_bounds,
                      grounded_input_measurement,method="prune",assignment_limit=100_000):
    """Complete finite graph/edge assignment projection on a measured full basis.

    A caller-supplied assertion does not prove delivered input fidelity. Each
    delivered input value needs a separately qualified integer-enclosing monitor
    interval. This bounded profile admits only singletons matching the frozen
    planned stimulus; uncertain or contradictory input fails closed. With exact
    Y, rational B=I-UY^-1 is unique if the mechanism exists. With bounded Y,
    interval row equations are necessary, not sufficient, hence exact replay
    of every unexcluded candidate. Exhaustive mode is the equally informed
    comparator. Neither mode assumes independent sensor errors: the observation
    box is an outer envelope. Full-rank panel changes acquisition cost/scope.
    """
    def reject(status):
        return Projection(status)
    if any(x is not True for x in (authenticated_inputs,grounded_family,grounded_mechanisms,
                                    grounded_bounds,grounded_input_measurement)):
        return reject("unsupported_external_transfer_contract")
    if method not in ("prune","exhaustive") or not _int(now) or not _int(assignment_limit,1,100_000) or type(consumed_challenges) is not frozenset:
        return reject("invalid_transfer_limits")
    try:
        if transfer_hash(plan)!=pinned_hash:
            return reject("unbound_transfer_profile")
    except (TypeError,ValueError):
        return reject("invalid_transfer_profile")
    p=plan;n=len(p.nodes)
    if p.scope in consumed_challenges:
        return reject("replayed_challenge")
    if now>p.expires or any(z>now or now-z>p.freshness for _,z in p.windows):
        return reject("stale_or_future_transfer_windows")
    if type(observations) is not tuple or len(observations)!=n:
        return reject("incomplete_full_basis")
    receipts=set(); delivered={}
    for t in observations:
        if (type(t) is not TransferObservation or t.scope!=p.scope or t.basis!=p.basis
                or not _int(t.regime,0,n-1) or t.regime in delivered or not _name(t.receipt_id) or t.receipt_id in receipts
                or not _int(t.captured) or not p.windows[t.regime][0]<=t.captured<=p.windows[t.regime][1]
                or not _bands(t.inputs,n) or not _bands(t.outputs,n)):
            return reject("transfer_scope_receipt_or_interval_mismatch")
        if any(lo!=hi for lo,hi in t.inputs):
            return reject("uncertain_delivered_source_input")
        if tuple(lo for lo,_ in t.inputs)!=p.stimuli[t.regime]:
            return reject("delivered_source_input_disagrees")
        delivered[t.regime]=t.outputs
        receipts.add(t.receipt_id)
    bounds=tuple(delivered[i] for i in range(n))
    space=sum(len(p.gains)**len(g) for g in p.graphs)
    if space>assignment_limit:
        return reject("transfer_assignments_incomplete")
    exact=all(lo==hi for row in bounds for lo,hi in row)
    survived=[]; examined=0
    index={v:i for i,v in enumerate(p.nodes)}
    if method=="prune" and exact:
        inverse=_inverse(_transpose(tuple(tuple(lo for lo,_ in row) for row in bounds)))
        if inverse is not None:
            # B = I - U Y^-1; stimulus and response columns share regime order.
            u=_transpose(p.stimuli)
            coefficients={(a,v):Fraction(i==j)-sum(u[j][k]*inverse[k][i] for k in range(n))
                          for i,a in enumerate(p.nodes) for j,v in enumerate(p.nodes)}
            actual={edge:value for edge,value in coefficients.items() if value}
            if all(value.denominator==1 and int(value) in p.gains and edge[0]!=edge[1]
                   for edge,value in actual.items()):
                for i,g in enumerate(p.graphs):
                    if set(g)==actual.keys():
                        weights=tuple(int(actual[edge]) for edge in g)
                        examined+=1
                        if _replay(p,g,weights,bounds):
                            survived.append((i,weights))
    else:
        # Cache row choices by their physical parent set; each necessary
        # equation is checked in every observed regime before combining rows.
        cache={}
        for i,g in enumerate(p.graphs):
            if method=="exhaustive":
                candidates=product(p.gains,repeat=len(g))
            else:
                rows=[]
                for v in p.nodes:
                    edge_ids=tuple(k for k,(_,b) in enumerate(g) if b==v)
                    parents=tuple(g[k][0] for k in edge_ids)
                    key=(v,parents)
                    if key not in cache:
                        allowed=[]
                        for weights in product(p.gains,repeat=len(parents)):
                            for regime,u in enumerate(p.stimuli):
                                lo,hi=bounds[regime][index[v]]
                                target=(lo-u[index[v]],hi-u[index[v]])
                                low=high=0
                                for a,w in zip(parents,weights,strict=True):
                                    left,right=bounds[regime][index[a]]
                                    low+=min(w*left,w*right);high+=max(w*left,w*right)
                                if target[0]>high or target[1]<low:
                                    break
                            else:
                                allowed.append(weights)
                        cache[key]=tuple(allowed)
                    rows.append((edge_ids,cache[key]))
                def combine(rows=tuple(rows),length=len(g)):
                    for vals in product(*(a for _,a in rows)):
                        weights=[0]*length
                        for (ids,_),chosen in zip(rows,vals,strict=True):
                            for k,w in zip(ids,chosen,strict=True):
                                weights[k]=w
                        yield tuple(weights)
                candidates=combine()
            for weights in candidates:
                examined+=1
                if _replay(p,g,weights,bounds):
                    survived.append((i,weights))
    survivors=tuple(sorted(survived))
    graph_ids=tuple(sorted({i for i,_ in survivors}))
    status="model_conditional" if survivors else "transfer_model_contradicted"
    return Projection(status,graph_ids,survivors,examined,space,method=="prune" and exact,n*n,n*n,False)
