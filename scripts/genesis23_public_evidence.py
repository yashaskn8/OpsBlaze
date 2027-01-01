"""Offline Ed25519 source authentication and transactional challenge consumption.

No private signing keys are needed or accepted. A trusted caller owns enrollment,
a trusted clock, the pinned public registry and experiment, and an exclusively
controlled local SQLite path. A rolled-back/copied ledger or forged trust root is
outside this prototype's guarantees. It never certifies physical causality.
"""
from dataclasses import dataclass, replace
import hashlib
import hmac
import secrets
import sqlite3

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .genesis22_evidence_admission import (
    Admission, Experiment, MAX_RECEIPTS, ROLES, Receipt, Source, _auth_bytes,
    _canonical, _digest, _hex, _int, _name, _scope, admit_evidence, experiment_hash,
    registry_hash,
)


@dataclass(frozen=True, slots=True)
class PublicSource:
    id: str
    tenant: str
    principal: str
    role: str
    verify_key: bytes
    valid_from: int
    valid_until: int


def public_registry_hash(registry):
    if (type(registry) is not tuple or not 5<=len(registry)<=32 or any(
        type(s) is not PublicSource or not _name(s.id) or not _name(s.tenant)
        or not _name(s.principal) or s.role not in ROLES or type(s.verify_key) is not bytes
        or len(s.verify_key)!=32 or not _int(s.valid_from) or not _int(s.valid_until)
        or s.valid_from>s.valid_until for s in registry)):
        raise ValueError("invalid public trust registry")
    if len({s.id for s in registry})!=len(registry) or len({s.verify_key for s in registry})!=len(registry):
        raise ValueError("reused source identity or public key")
    roles={}
    for source in registry:
        key=(source.tenant,source.principal)
        if key in roles and roles[key]!=source.role:
            raise ValueError("independent roles share a principal")
        roles[key]=source.role
    return _digest(_canonical(sorted((s.id,s.tenant,s.principal,s.role,s.verify_key.hex(),
                                      s.valid_from,s.valid_until) for s in registry)))


def _reject(detail):
    return Admission("unsupported",detail)


def verify_public_evidence(*,registry,pinned_registry_hash,experiment,pinned_experiment_hash,receipts,
                           now,consumed_challenges,state_limit=50000):
    """Verify independently attributable Ed25519 source envelopes and project conditional effects.

    Receipt.mac is the transport field carrying a 64-byte Ed25519 detached
    signature in this adapter; it is NEVER interpreted as an incoming HMAC.
    The reusable numerical/admission core receives only authenticated receipts
    via ephemeral, private in-process HMAC dispatch. No external party can
    invoke this adapter with a symmetric MAC and no signer key is retained.
    """
    if not _hex(pinned_registry_hash) or not _hex(pinned_experiment_hash) or not _int(now):
        return _reject("invalid_pinned_root_experiment_or_clock")
    try:
        if (not hmac.compare_digest(public_registry_hash(registry),pinned_registry_hash)
                or not hmac.compare_digest(experiment_hash(experiment),pinned_experiment_hash)):
            return _reject("trust_root_or_experiment_mismatch")
    except (ValueError,TypeError):
        return _reject("invalid_pinned_root_or_experiment")
    if type(consumed_challenges) is not frozenset:
        return _reject("untrusted_replay_ledger")
    if _scope(experiment) in consumed_challenges:
        return _reject("replayed_challenge")
    if (type(receipts) is not tuple or len(receipts)!=1+4*len(experiment.sites)*len(experiment.blocks)
            or len(receipts)>MAX_RECEIPTS):
        return _reject("incomplete_or_oversized_panel")
    selected={s.id:s for s in registry if s.tenant==experiment.tenant}
    if len(selected)<5:
        return _reject("tenant_registry_not_enrolled")
    # Verify signatures before translating any source bytes to internal dispatch.
    for r in receipts:
        if (type(r) is not Receipt or not _name(r.source) or r.source not in selected or not _name(r.id)
                or type(r.role) is not str or r.role!=selected[r.source].role
                or type(r.scope) is not tuple or r.scope!=_scope(experiment)
                or not _name(r.site) or not _name(r.block)
                or not _int(r.issued) or r.issued>now or not selected[r.source].valid_from<=r.issued<=selected[r.source].valid_until
                or not selected[r.source].valid_from<=now<=selected[r.source].valid_until
                or not _hex(r.content_hash) or type(r.payload) is not bytes or len(r.payload)>4096
                or type(r.mac) is not bytes or len(r.mac)!=64):
            return _reject("public_source_scope_or_key_lifetime")
        if not hmac.compare_digest(hashlib.sha256(r.payload).hexdigest(),r.content_hash):
            return _reject("public_payload_hash_mismatch")
        try:
            Ed25519PublicKey.from_public_bytes(selected[r.source].verify_key).verify(r.mac,_auth_bytes(r))
        except (InvalidSignature,ValueError):
            return _reject("public_signature_failed")
    internal=tuple(Source(s.id,s.principal,s.role,secrets.token_bytes(32),s.valid_from,s.valid_until)
                   for s in selected.values())
    keys={s.id:s.key for s in internal}
    verified=tuple(replace(r,mac=hmac.digest(keys[r.source],_auth_bytes(r),"sha256")) for r in receipts)
    return admit_evidence(registry=internal,pinned_registry_hash=registry_hash(internal),
                          experiment=experiment,pinned_experiment_hash=pinned_experiment_hash,
                          receipts=verified,now=now,consumed_challenges=consumed_challenges,state_limit=state_limit)


def admit_once(database_path, *,registry,pinned_registry_hash,experiment,pinned_experiment_hash,
               receipts,now,state_limit=50000):
    """Authenticate/project and atomically consume a scope in a caller-owned local ledger.

    Both comparison of last observed trusted time and unique scope insertion use
    one SQLite write transaction. A caller must use this entry point, not the
    pure verifier, to enforce replay. The returned result is released only after
    commit. No raw receipts, secrets or result effects are written to disk.
    """
    if type(database_path) is not str or not database_path or database_path==":memory:" or not _int(now):
        return _reject("persistent_local_ledger_and_clock_required")
    if type(experiment) is not Experiment:
        return _reject("invalid_experiment")
    try:
        experiment_hash(experiment)
    except (TypeError,ValueError):
        return _reject("invalid_experiment")
    connection=None
    try:
        connection=sqlite3.connect(database_path,timeout=5,isolation_level=None)
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("CREATE TABLE IF NOT EXISTS admission_clock (singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_seen INTEGER NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS admission_consumed (tenant TEXT NOT NULL, experiment TEXT NOT NULL, epoch TEXT NOT NULL, challenge TEXT NOT NULL, accepted_at INTEGER NOT NULL, PRIMARY KEY(tenant,experiment,epoch,challenge))")
        row=connection.execute("SELECT last_seen FROM admission_clock WHERE singleton=1").fetchone()
        if row is not None and now<row[0]:
            connection.rollback()
            return _reject("trusted_clock_rollback")
        connection.execute("INSERT INTO admission_clock(singleton,last_seen) VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET last_seen=excluded.last_seen",(now,))
        scope=_scope(experiment)
        if connection.execute("SELECT 1 FROM admission_consumed WHERE tenant=? AND experiment=? AND epoch=? AND challenge=?",scope).fetchone():
            connection.commit()
            return _reject("replayed_challenge")
        result=verify_public_evidence(registry=registry,pinned_registry_hash=pinned_registry_hash,
                   experiment=experiment,pinned_experiment_hash=pinned_experiment_hash,receipts=receipts,
                   now=now,consumed_challenges=frozenset(),state_limit=state_limit)
        if result.status in ("model_conditional_complete","model_conditional_partial"):
            connection.execute("INSERT INTO admission_consumed(tenant,experiment,epoch,challenge,accepted_at) VALUES(?,?,?,?,?)",(*scope,now))
        connection.commit()
        return result
    except (sqlite3.Error,OSError):
        if connection is not None:
            try:
                connection.rollback()
            except sqlite3.Error:
                pass
        return _reject("atomic_replay_ledger_unavailable")
    finally:
        if connection is not None:
            connection.close()
