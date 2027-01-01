"""Offline asymmetric verification and atomic replay qualification."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import hmac
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scripts.genesis22_evidence_admission import _auth_bytes, _canonical, experiment_hash, receipt_manifest
from scripts.genesis22_evidence_lab import fixture, make_rows
from scripts.genesis23_public_evidence import PublicSource, public_registry_hash, verify_public_evidence, admit_once


def signed_public(registry,private,rows):
    keys={s.id:private[s.id] for s in registry}
    return tuple(replace(r,mac=keys[r.source].sign(_auth_bytes(r))) for r in rows)


class PublicGateTests(unittest.TestCase):
    def setUp(self):
        self.symmetric,self.plan=fixture()
        self.private={s.id:Ed25519PrivateKey.generate() for s in self.symmetric}
        self.registry=tuple(PublicSource(s.id,self.plan.tenant,s.principal,s.role,
                           self.private[s.id].public_key().public_bytes(Encoding.Raw,PublicFormat.Raw),
                           s.valid_from,s.valid_until) for s in self.symmetric)
        self.panels=[(s,b,a+g*loading,0,g,h,0,0) for b,_,_ in self.plan.blocks
                     for s,loading,a,g,h in (("x",1,3,1,0),("y",2,0,1,0))]
        self.rows=signed_public(self.registry,self.private,make_rows(self.symmetric,self.plan,self.panels))

    def opts(self,**overrides):
        return dict(dict(registry=self.registry,pinned_registry_hash=public_registry_hash(self.registry),
                    experiment=self.plan,pinned_experiment_hash=experiment_hash(self.plan),
                    receipts=self.rows,now=170),**overrides)

    def verify(self,**overrides):
        return verify_public_evidence(**self.opts(**overrides),consumed_challenges=frozenset())

    def test_signature_verifies_but_verifier_cannot_sign(self):
        result=self.verify()
        self.assertEqual(result.forced,("x",))
        self.assertEqual(result.status,"model_conditional_complete")
        self.assertFalse(result.causally_certified)
        # A 32-byte symmetric MAC or a MAC expanded to signature length is not an Ed25519 signature.
        r=self.rows[0]
        pseudo=hmac.digest(self.registry[0].verify_key,_auth_bytes(r),"sha256")
        for bogus in (pseudo,pseudo*2,Ed25519PrivateKey.generate().sign(_auth_bytes(r)),r.mac[::-1]):
            self.assertEqual(self.verify(receipts=(replace(r,mac=bogus),*self.rows[1:])).status,"unsupported")

    def test_content_and_cross_tenant_bindings(self):
        r=self.rows[0]
        for altered in (replace(r,payload=b"{}"),replace(r,scope=("other",*r.scope[1:])),
                        replace(r,issued=r.issued+1),replace(r,block="wrong")):
            self.assertEqual(self.verify(receipts=(altered,*self.rows[1:])).status,"unsupported")
        other=tuple(replace(s,tenant="other") for s in self.registry)
        self.assertEqual(self.verify(registry=other,pinned_registry_hash=public_registry_hash(other)).status,"unsupported")
        other_key=Ed25519PrivateKey.generate()
        cross=PublicSource("cross","other","isolated","target",other_key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw),0,2000)
        fake=replace(r,source=cross.id)
        fake=replace(fake,mac=other_key.sign(_auth_bytes(fake)))
        all_registry=(*self.registry,cross)
        self.assertEqual(self.verify(registry=all_registry,pinned_registry_hash=public_registry_hash(all_registry),
                                     receipts=(fake,*self.rows[1:])).status,"unsupported")

    def test_rotation_requires_new_key_and_manifest(self):
        source=self.registry[0]
        old=replace(source,valid_until=160)
        private=Ed25519PrivateKey.generate()
        new=replace(source,id="target-v2",valid_from=150,
                    verify_key=private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))
        registry=(old,*self.registry[1:],new)
        opts=dict(registry=registry,pinned_registry_hash=public_registry_hash(registry))
        self.assertEqual(self.verify(**opts).status,"unsupported")
        rotated=tuple(replace(r,source=new.id,mac=b"") if r.role=="target" else r for r in self.rows[:-1])
        rotated=tuple(replace(r,mac=private.sign(_auth_bytes(r))) if r.role=="target" else r for r in rotated)
        review=replace(self.rows[-1],payload=_canonical(dict(manifest=receipt_manifest(rotated),method=self.plan.method,
                       experiment=experiment_hash(self.plan),status="bounded_model_conditionally_supported")))
        review=replace(review,content_hash=hashlib.sha256(review.payload).hexdigest())
        review=replace(review,mac=self.private["review"].sign(_auth_bytes(review)))
        self.assertEqual(self.verify(receipts=(*rotated,review),**opts).forced,("x",))

    def test_signed_deception_is_not_causal_proof(self):
        # All ordinary values are real, but a trusted instrument falsely excludes a
        # +3 cointervention at x; true direct effects are empty. Signatures don't
        # establish the exclusion restriction or physical meaning.
        signed_rows=signed_public(self.registry,self.private,make_rows(self.symmetric,self.plan,self.panels,mode="hidden"))
        q=self.verify(receipts=signed_rows)
        self.assertEqual(q.forced,("x",))
        self.assertFalse(q.causally_certified)
        self.assertEqual(q.status,"model_conditional_complete")

    def test_atomic_concurrent_replay_and_clock_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=str(Path(directory)/"ledger.sqlite")
            with ThreadPoolExecutor(max_workers=6) as pool:
                jobs=[pool.submit(admit_once,path,**self.opts()) for _ in range(6)]
                results=[j.result() for j in jobs]
            self.assertEqual(sum(r.status=="model_conditional_complete" for r in results),1)
            self.assertEqual(sum(r.detail=="replayed_challenge" for r in results),5)
            self.assertEqual(admit_once(path,**self.opts()).detail,"replayed_challenge")
            self.assertEqual(admit_once(path,**self.opts(now=169)).detail,"trusted_clock_rollback")
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM admission_consumed").fetchone()[0],1)
            self.assertFalse(any(r.causally_certified for r in results))

    def test_ledger_unavailable_withholds(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(admit_once(str(Path(directory)/"missing"/"ledger"),**self.opts()).status,"unsupported")
        self.assertEqual(admit_once(":memory:",**self.opts()).status,"unsupported")


if __name__=="__main__":
    unittest.main()
