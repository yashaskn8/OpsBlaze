"""Research-only robust partial identification from enrolled independent observer channels.

An at-most-f GLOBAL Byzantine observer contract, independently calibrated physical
coverage/measurement error, and authentic target/sham/operator receipts are
assumptions. Neither cryptographic quorum nor consensus establishes those facts.
This pure verifier cannot make causal certifications or consume a durable nonce.
"""
from dataclasses import asdict, dataclass
import hmac
from itertools import combinations
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .genesis22_evidence_admission import (
    Admission, Receipt, _auth_bytes, _canonical, _digest, _hex, _int, _name, _scope, experiment_hash,
    receipt_manifest,
)
from .genesis23_public_evidence import public_registry_hash


@dataclass(frozen=True, slots=True)
class ObserverPolicy:
    experiment_digest: str
    observers: tuple[str,...]
    basis: str
    max_corrupt: int
    common_blind: int | None
    residual_blind: int | None


def policy_hash(policy):
    if (type(policy) is not ObserverPolicy or not _hex(policy.experiment_digest)
            or not _name(policy.basis) or type(policy.observers) is not tuple
            or not 3<=len(policy.observers)<=7 or not all(_name(x) for x in policy.observers)
            or len(set(policy.observers))!=len(policy.observers)
            or not _int(policy.max_corrupt,0,2) or len(policy.observers)<=2*policy.max_corrupt
            or any(x is not None and not _int(x,0,128)
                   for x in (policy.common_blind,policy.residual_blind))):
        raise ValueError("invalid observer policy")
    return _digest(_canonical(asdict(policy)))


def _band(v):
    return type(v) is list and len(v)==2 and all(_int(x,-10**6,10**6) for x in v) and v[0]<=v[1]


def project_quorum(*,registry,pinned_registry_hash,experiment,pinned_experiment_hash,
                   policy,pinned_policy_hash,receipts,now,consumed_challenges,state_limit=100000):
    """Enumerate every observer set of size n-f and union feasible effects.

    A corrupt source is allowed to lie about ALL sites and blocks. An honest
    source's reported intervals, expanded by the separately grounded blind-spot
    bound, must contain its physical common-factor and residual quantities.
    Reject if an intersecting observer set permits out-of-profile nuisance or
    lacks observation; do not condition inconvenient evidence away. Contradictory
    measurement intersections imply at least one member cannot meet this
    calibrated-observer premise; discard only such subsets. Unknown assumptions,
    incomplete search or a model inconsistency with any viable subset withhold
    results. Public signatures establish provenance, not the f or coverage bound.
    """
    def reject(reason):
        return Admission("unsupported",reason)
    if (not _hex(pinned_registry_hash) or not _hex(pinned_experiment_hash) or not _hex(pinned_policy_hash)
            or not _int(now) or not _int(state_limit,1,100000) or type(consumed_challenges) is not frozenset):
        return reject("invalid_trust_inputs")
    try:
        if (not hmac.compare_digest(public_registry_hash(registry),pinned_registry_hash)
                or not hmac.compare_digest(experiment_hash(experiment),pinned_experiment_hash)
                or not hmac.compare_digest(policy_hash(policy),pinned_policy_hash)):
            return reject("unpinned_registry_experiment_or_policy")
    except (TypeError,ValueError):
        return reject("invalid_trust_inputs")
    p=experiment
    if policy.experiment_digest!=pinned_experiment_hash:
        return reject("policy_not_bound_to_experiment")
    if policy.common_blind is None or policy.residual_blind is None:
        return reject("uncalibrated_blind_spot")
    scope=_scope(p)
    if scope in consumed_challenges:
        return reject("replayed_challenge")
    windows={b:(start,end) for b,start,end in p.blocks}
    if now>p.expires or any(now-end>p.freshness or end>now for _,_,end in p.blocks):
        return reject("stale_or_future_experiment")
    sources={s.id:s for s in registry if s.tenant==p.tenant}
    n=len(policy.observers)
    if (any(o not in sources or sources[o].role!="control" for o in policy.observers)
            or len({sources[o].principal for o in policy.observers})!=n):
        return reject("observers_not_independently_enrolled")
    if (type(receipts) is not tuple or len(receipts)!=1+(3+n)*len(p.sites)*len(p.blocks)
            or len(receipts)>2561):
        return reject("incomplete_or_oversized_panel")
    ids=set()
    entries={}
    reviewer=None
    others=[]
    for r in receipts:
        if (type(r) is not Receipt or not _name(r.source) or r.source not in sources
                or r.role!=sources[r.source].role or not _name(r.id) or r.id in ids
                or type(r.scope) is not tuple or r.scope!=scope or not _name(r.site) or not _name(r.block)
                or not _int(r.issued) or now-r.issued<0 or now-r.issued>p.freshness
                or not sources[r.source].valid_from<=r.issued<=sources[r.source].valid_until
                or not sources[r.source].valid_from<=now<=sources[r.source].valid_until
                or type(r.payload) is not bytes or len(r.payload)>4096 or not _hex(r.content_hash)
                or type(r.mac) is not bytes or len(r.mac)!=64):
            return reject("scope_source_identity_or_lifetime")
        if not hmac.compare_digest(_digest(r.payload),r.content_hash):
            return reject("modified_payload")
        try:
            Ed25519PublicKey.from_public_bytes(sources[r.source].verify_key).verify(r.mac,_auth_bytes(r))
            body=json.loads(r.payload)
            if type(body) is not dict or _canonical(body)!=r.payload:
                return reject("noncanonical_payload")
        except (ValueError,TypeError,UnicodeError,RecursionError,InvalidSignature):
            return reject("invalid_signature_or_payload")
        ids.add(r.id)
        if r.role=="review":
            if reviewer is not None or (r.site,r.block)!=("panel","panel"):
                return reject("invalid_panel_review")
            reviewer=r,body
            continue
        if r.site not in p.sites or r.block not in windows or r.issued<windows[r.block][1]:
            return reject("unexpected_or_early_receipt")
        key=(r.site,r.block,r.source if r.role=="control" else r.role)
        # Explicit type discriminator avoids observer IDs colliding with role names.
        key=(r.role=="control",*key)
        if key in entries or r.role=="control" and r.source not in policy.observers:
            return reject("duplicate_or_unenrolled_observation")
        entries[key]=r,body
        others.append(r)
    if reviewer is None:
        return reject("missing_review")
    rr,rb=reviewer
    if rr.issued<max(r.issued for r in others) or rb!={"manifest":receipt_manifest(tuple(others)),
                "method":p.method,"experiment":pinned_experiment_hash,"policy":pinned_policy_hash,
                "status":"conditional_observer_review"}:
        return reject("unbound_review")
    quantities=("common_restore","common_sham","local_residual","sham_residual")
    measured={}
    for s in p.sites:
        for b in windows:
            if any((False,s,b,k) not in entries for k in ("target","sham","operator")):
                return reject("missing_pair")
            t,td=entries[False,s,b,"target"]; z,zd=entries[False,s,b,"sham"]; o,od=entries[False,s,b,"operator"]
            for body in (td,zd):
                if (set(body)!={"start","end","before","after"} or (body["start"],body["end"])!=windows[b]
                        or not all(_int(body[k],-10**9,10**9) for k in body)):
                    return reject("bad_measurement_scope")
            if (od!={"target":t.id,"sham":z.id,"operation":"local_mechanism_restore","start":windows[b][0],"end":windows[b][1]}
                    or type(od["start"]) is not int or type(od["end"]) is not int):
                return reject("invalid_operation_binding")
            measured[s,b]={}
            for observer in policy.observers:
                if (True,s,b,observer) not in entries:
                    return reject("missing_observer")
                _,cd=entries[True,s,b,observer]
                if (set(cd)!={"target","sham","operation","start","end","basis","coverage",*quantities}
                        or cd["target"]!=t.id or cd["sham"]!=z.id or cd["operation"]!=o.id
                        or cd["basis"]!=policy.basis or (cd["start"],cd["end"])!=windows[b]
                        or type(cd["start"]) is not int or type(cd["end"]) is not int):
                    return reject("observer_quantity_or_pair_mismatch")
                if cd["coverage"]=="unknown":
                    if any(cd[k] is not None for k in quantities):
                        return reject("unknown_observer_has_values")
                    measured[s,b][observer]=None
                elif cd["coverage"]=="calibrated_physical_channels" and all(_band(cd[k]) for k in quantities):
                    measured[s,b][observer]=tuple((cd[k][0]-delta,cd[k][1]+delta) for k,delta in
                           zip(quantities,(policy.common_blind,policy.common_blind,policy.residual_blind,policy.residual_blind),strict=True))
                else:
                    return reject("unsupported_observer_coverage")
            measured[s,b][None]=(td["before"]-td["after"],zd["before"]-zd["after"])

    caps=(p.drift_limit,p.drift_limit,p.residual_limit,p.sham_residual_limit)
    visits=0
    all_forced=None
    all_possible=set()
    for subset in combinations(policy.observers,n-policy.max_corrupt):
        counts={}
        incompatible=False
        unresolved=False
        for cell,observations in measured.items():
            available=[observations[x] for x in subset if observations[x] is not None]
            if not available:
                unresolved=True
                continue
            intersection=tuple((max(r[i][0] for r in available),min(r[i][1] for r in available)) for i in range(4))
            if any(lo>hi for lo,hi in intersection):
                incompatible=True
                break
            counts[cell]=intersection
        if incompatible:
            continue  # This entire subset cannot be honest under the shared measurement contract.
        if unresolved:
            return reject("viable_observer_subset_has_unknown_quantity")
        if any(lo < -cap or hi > cap for bands in counts.values() for (lo,hi),cap in zip(bands,caps,strict=True)):
            return reject("viable_observer_subset_exceeds_model_envelope")
        states={tuple((-10**12,10**12) for _ in p.sites)}
        def domain(lo,hi):
            return lo<=0<=hi,lo<=-p.effect_floor or hi>=p.effect_floor
        for b in windows:
            rows=tuple((measured[s,b][None],counts[s,b]) for s in p.sites)
            gl=max(bands[0][0] for _,bands in rows); gh=min(bands[0][1] for _,bands in rows)
            hl=max(bands[1][0] for _,bands in rows); hh=min(bands[1][1] for _,bands in rows)
            if gl>gh or hl>hh or max(abs(gl-hh),abs(gh-hl))>p.mismatch:
                return reject("viable_subset_contradicts_common_factor_or_mismatch")
            hs=[h for h in range(hl,hh+1) if all(
                bands[3][0]<=sham-a*h<=bands[3][1]
                for ((_,sham),bands),a in zip(rows,p.loadings,strict=True))]
            if not hs:
                return reject("viable_subset_contradicts_shams")
            gs=range(max(gl,hs[0]-p.mismatch),min(gh,hs[-1]+p.mismatch)+1)
            new=set()
            for g in gs:
                candidate=tuple((d-a*g-bands[2][1],d-a*g-bands[2][0])
                                for ((d,_),bands),a in zip(rows,p.loadings,strict=True))
                for box in states:
                    visits+=1
                    if visits>state_limit:
                        return reject("quorum_projection_incomplete")
                    temp=tuple((max(lo,c),min(hi,d)) for (lo,hi),(c,d) in zip(box,candidate,strict=True))
                    if all(lo<=hi and any(domain(lo,hi)) for lo,hi in temp):
                        new.add(temp)
            if not new:
                return reject("viable_subset_contradicts_effect_contract")
            states=new
        forced={s for i,s in enumerate(p.sites) if not any(domain(*row[i])[0] for row in states)}
        possible={s for i,s in enumerate(p.sites) if any(domain(*row[i])[1] for row in states)}
        all_forced=forced if all_forced is None else all_forced & forced
        all_possible.update(possible)
    if all_forced is None:
        return reject("no_compatible_observer_quorum")
    return Admission("model_conditional_complete" if all_forced==all_possible else "model_conditional_partial",
                     "bounded_observer_contamination_not_causal_certification",
                     tuple(s for s in p.sites if s in all_forced),tuple(s for s in p.sites if s in all_possible),
                     tuple(s for s in p.sites if s not in all_possible),False,scope)
