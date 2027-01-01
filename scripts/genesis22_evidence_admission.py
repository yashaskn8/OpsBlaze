"""Offline evidence trust-boundary prototype. HMAC models authenticated local channels.

An external trusted verifier owns keys, the pinned trust registry, pre-enrolled
experiment plans, clock and atomic replay ledger. This function performs no I/O
and cannot authenticate physical truth, hidden exclusion restrictions, or the
honesty of trusted signers. It never emits a causal certification.
"""
from dataclasses import dataclass, asdict, field
import hashlib
import hmac
import json

ROLES=("target","sham","operator","control","review")
MAX_RECEIPTS=1025


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _name(v):
    return type(v) is str and 0<len(v)<=96 and v.isascii() and all(c.isalnum() or c in "-_.:" for c in v)


def _int(v,l=0,h=10**12):
    return type(v) is int and l<=v<=h


def _hex(v):
    return type(v) is str and len(v)==64 and all(c in "0123456789abcdef" for c in v)


def _interval(v,cap):
    return type(v) is list and len(v)==2 and all(_int(a,-cap,cap) for a in v) and v[0]<=v[1]


@dataclass(frozen=True, slots=True)
class Source:
    id: str
    principal: str
    role: str
    key: bytes = field(repr=False)
    valid_from: int
    valid_until: int


@dataclass(frozen=True, slots=True)
class Experiment:
    tenant: str
    experiment: str
    epoch: str
    challenge: str
    method: str
    sites: tuple[str,...]
    loadings: tuple[int,...]
    blocks: tuple[tuple[str,int,int],...]
    expires: int
    freshness: int
    effect_floor: int
    drift_limit: int
    mismatch: int
    residual_limit: int
    sham_residual_limit: int


@dataclass(frozen=True, slots=True)
class Receipt:
    source: str
    role: str
    scope: tuple[str,str,str,str]
    site: str
    block: str
    id: str
    issued: int
    payload: bytes
    content_hash: str
    mac: bytes


@dataclass(frozen=True, slots=True)
class Admission:
    status: str
    detail: str
    forced: tuple[str,...]=()
    possible: tuple[str,...]=()
    ruled_out: tuple[str,...]=()
    causally_certified: bool=False
    consume_challenge: tuple[str,...]=()


def _scope(p):
    return p.tenant,p.experiment,p.epoch,p.challenge


def registry_hash(registry):
    if (type(registry) is not tuple or not 5<=len(registry)<=32 or any(
        type(s) is not Source or not _name(s.id) or not _name(s.principal) or s.role not in ROLES
        or type(s.key) is not bytes or len(s.key)!=32 or not _int(s.valid_from)
        or not _int(s.valid_until) or s.valid_until<s.valid_from for s in registry)):
        raise ValueError("invalid immutable trust registry")
    if (len({s.id for s in registry})!=len(registry)
            or len({s.key for s in registry})!=len(registry)):
        raise ValueError("duplicate source identities or shared channel keys")
    principals={}
    for s in registry:
        if s.principal in principals and principals[s.principal]!=s.role:
            raise ValueError("independent roles use the same principal")
        principals[s.principal]=s.role
    return _digest(_canonical(sorted((s.id,s.principal,s.role,_digest(s.key),s.valid_from,s.valid_until) for s in registry)))


def experiment_hash(p):
    if type(p) is not Experiment:
        raise ValueError("invalid experiment")
    if (not all(_name(v) for v in (*_scope(p),p.method)) or type(p.sites) is not tuple
            or not 1<=len(p.sites)<=16 or not all(_name(v) for v in p.sites)
            or len(set(p.sites))!=len(p.sites) or type(p.loadings) is not tuple
            or len(p.loadings)!=len(p.sites) or not all(_int(v,-32,32) for v in p.loadings)
            or type(p.blocks) is not tuple or not 2<=len(p.blocks)<=16
            or not _int(p.expires) or not _int(p.freshness,1,3600*24)
            or not _int(p.effect_floor,1,10**6) or not _int(p.drift_limit,0,128)
            or not _int(p.mismatch,0,256) or not _int(p.residual_limit,0,10**6)
            or not _int(p.sham_residual_limit,0,10**6)):
        raise ValueError("invalid pre-enrolled experiment profile")
    if any(type(b) is not tuple or len(b)!=3 or not _name(b[0])
           or not _int(b[1]) or not _int(b[2]) or not b[1]<b[2]<=p.expires for b in p.blocks):
        raise ValueError("invalid experiment time windows")
    if len({b[0] for b in p.blocks})!=len(p.blocks):
        raise ValueError("duplicate experiment block")
    windows=sorted((start,end) for _,start,end in p.blocks)
    if any(end>next_start for (_,end),(next_start,_) in zip(windows,windows[1:])):
        raise ValueError("overlapping enrolled block windows")
    return _digest(_canonical(asdict(p)))


def _auth_bytes(record):
    return _canonical([record.source,record.role,record.scope,record.site,record.block,
                       record.id,record.issued,record.content_hash])


def receipt_manifest(receipts):
    return _digest(_canonical(sorted(_digest(_auth_bytes(r)) for r in receipts)))


def admit_evidence(*,registry,pinned_registry_hash,experiment,pinned_experiment_hash,
                   receipts,now,consumed_challenges,state_limit=50000):
    """Return unsupported or a strictly conditional local-effect projection.

    Signed instruments must represent externally grounded calibrated controls.
    Independent control channels must observe bounded common-factor and residual
    envelopes directly. Their stated coverage of all physically relevant nuisance
    still requires separate real experimental validation. This function cannot
    turn a trusted signer, fresh MAC, or self-declared review into causal truth.
    Replay must be committed atomically by the trusted caller after admission;
    a mutable/rolled-back caller ledger provides no replay protection.
    """
    def reject(reason):
        return Admission("unsupported",reason)
    if type(consumed_challenges) is not frozenset or not _int(now) or not _int(state_limit,1,50000):
        return reject("untrusted_clock_ledger_or_limit")
    if not _hex(pinned_registry_hash) or not _hex(pinned_experiment_hash):
        return reject("invalid_trust_root_or_experiment")
    try:
        if not hmac.compare_digest(registry_hash(registry),pinned_registry_hash):
            return reject("trust_root_mismatch")
        if not hmac.compare_digest(experiment_hash(experiment),pinned_experiment_hash):
            return reject("experiment_not_pre_enrolled")
    except (TypeError,ValueError):
        return reject("invalid_trust_root_or_experiment")
    p=experiment
    scope=_scope(p)
    if scope in consumed_challenges:
        return reject("replayed_challenge")
    if now>p.expires or any(now-end>p.freshness or end>now for _,_,end in p.blocks):
        return reject("stale_or_future_experiment")
    if type(receipts) is not tuple or len(receipts)!=1+4*len(p.blocks)*len(p.sites) or len(receipts)>MAX_RECEIPTS:
        return reject("incomplete_or_oversized_panel")
    sources={s.id:s for s in registry}
    windows={b:(start,end) for b,start,end in p.blocks}
    records={}
    ids=set()
    review=None
    other=[]
    for r in receipts:
        if (type(r) is not Receipt or not _name(r.source) or r.source not in sources
                or type(r.role) is not str or r.role not in ROLES or r.role!=sources[r.source].role
                or type(r.scope) is not tuple or r.scope!=scope or not _name(r.id)
                or r.id in ids or not _int(r.issued) or r.issued>now
                or now-r.issued>p.freshness or not sources[r.source].valid_from<=r.issued<=sources[r.source].valid_until
                or not sources[r.source].valid_from<=now<=sources[r.source].valid_until
                or type(r.payload) is not bytes or len(r.payload)>4096
                or not _hex(r.content_hash)
                or type(r.mac) is not bytes or len(r.mac)!=32 or type(r.site) is not str or type(r.block) is not str
                or len(r.site)>96 or len(r.block)>96):
            return reject("source_role_scope_identity_or_time")
        if (not hmac.compare_digest(_digest(r.payload),r.content_hash)
                or not hmac.compare_digest(hmac.digest(sources[r.source].key,_auth_bytes(r),"sha256"),r.mac)):
            return reject("authentication_failed")
        ids.add(r.id)
        try:
            body=json.loads(r.payload)
            if type(body) is not dict or _canonical(body)!=r.payload:
                return reject("noncanonical_payload")
        except (ValueError,UnicodeError,TypeError,RecursionError):
            return reject("invalid_payload")
        if r.role=="review":
            if review is not None or r.site!="panel" or r.block!="panel":
                return reject("review_scope_mismatch")
            review=r,body
            continue
        other.append(r)
        key=(r.site,r.block,r.role)
        if r.site not in p.sites or r.block not in windows or key in records:
            return reject("unexpected_or_reused_pair_cell")
        if r.issued<windows[r.block][1]:
            return reject("premature_receipt")
        records[key]=r,body
    if review is None:
        return reject("missing_independent_review")
    rr,rb=review
    if rr.issued<max(r.issued for r in other) or rb!={"manifest":receipt_manifest(tuple(other)),
                                                   "method":p.method,"experiment":pinned_experiment_hash,
                                                   "status":"bounded_model_conditionally_supported"}:
        return reject("review_not_bound_to_complete_evidence")
    data={}
    for s in p.sites:
        for b in windows:
            if not all((s,b,k) in records for k in ROLES[:-1]):
                return reject("incomplete_pair")
            t,td=records[s,b,"target"]; z,zd=records[s,b,"sham"]
            o,od=records[s,b,"operator"]; c,cd=records[s,b,"control"]
            for body in (td,zd):
                if (set(body)!={"start","end","before","after"}
                        or (body["start"],body["end"])!=windows[b]
                        or not all(_int(body[x],-10**9,10**9) for x in body)):
                    return reject("measurement_window_or_schema")
            if (od!={"target":t.id,"sham":z.id,"operation":"local_mechanism_restore",
                    "start":windows[b][0],"end":windows[b][1]}
                    or type(od["start"]) is not int or type(od["end"]) is not int):
                return reject("intervention_scope_or_type_not_bound")
            required={"target","sham","operation","start","end","common_restore","common_sham",
                      "local_residual","sham_residual","coverage"}
            if (set(cd)!=required or cd["target"]!=t.id or cd["sham"]!=z.id or cd["operation"]!=o.id
                    or (cd["start"],cd["end"])!=windows[b] or type(cd["start"]) is not int or type(cd["end"]) is not int
                    or cd["coverage"]!="externally_calibrated_observed_channels"):
                return reject("control_scope_or_observability_not_supported")
            if not all(_interval(cd[k],cap) for k,cap in
                       (("common_restore",p.drift_limit),("common_sham",p.drift_limit),
                        ("local_residual",p.residual_limit),("sham_residual",p.sham_residual_limit))):
                return reject("control_exceeds_calibrated_envelope")
            data[s,b]=td["before"]-td["after"],zd["before"]-zd["after"],cd

    def domain(lo,hi):
        return lo<=0<=hi,lo<=-p.effect_floor or hi>=p.effect_floor

    states={tuple((-10**12,10**12) for _ in p.sites)}
    visits=0
    for b in windows:
        rows=tuple(data[s,b] for s in p.sites)
        gl=max(cd["common_restore"][0] for _,_,cd in rows); gh=min(cd["common_restore"][1] for _,_,cd in rows)
        hl=max(cd["common_sham"][0] for _,_,cd in rows); hh=min(cd["common_sham"][1] for _,_,cd in rows)
        allowed_h=[h for h in range(hl,hh+1) if all(
            cd["sham_residual"][0]<=sham-a*h<=cd["sham_residual"][1]
            for (_,sham,cd),a in zip(rows,p.loadings,strict=True))]
        if not allowed_h or gl>gh:
            return reject("contradictory_independent_controls")
        choices=[]
        for g in range(max(gl,allowed_h[0]-p.mismatch),min(gh,allowed_h[-1]+p.mismatch)+1):
            choices.append(tuple((d-a*g-cd["local_residual"][1],d-a*g-cd["local_residual"][0])
                                 for (d,_,cd),a in zip(rows,p.loadings,strict=True)))
        next_states=set()
        for box in states:
            for candidate in choices:
                visits+=1
                if visits>state_limit:
                    return reject("projection_budget_exhausted")
                result=tuple((max(a,c),min(z,d)) for (a,z),(c,d) in zip(box,candidate,strict=True))
                if all(lo<=hi and any(domain(lo,hi)) for lo,hi in result):
                    next_states.add(result)
        if not next_states:
            return reject("experimental_model_contradicted")
        states=next_states
    forced=[]; possible=[]; ruled_out=[]
    for i,s in enumerate(p.sites):
        present=any(domain(*q[i])[1] for q in states)
        absent=any(domain(*q[i])[0] for q in states)
        if present: possible.append(s)
        if not present: ruled_out.append(s)
        if not absent: forced.append(s)
    return Admission("model_conditional_complete" if forced==possible else "model_conditional_partial",
                     "authenticated_observations_not_causal_certification",tuple(forced),tuple(possible),tuple(ruled_out),
                     False,scope)
