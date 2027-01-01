"""Signed fixture and independent-control trust red team."""
from dataclasses import replace
import hmac
import json
import unittest

from scripts.genesis22_evidence_lab import fixture, make_rows, signed, add_review, evaluate, redteam
from scripts.genesis22_evidence_admission import registry_hash, experiment_hash, _auth_bytes


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.registry,self.plan=fixture()
        panels=[(s,b,a+g*loading,0,g,h,0,0) for b,_,_ in self.plan.blocks
                for s,loading,a,g,h in (("x",1,3,1,0),("y",2,0,1,0))]
        self.rows=make_rows(self.registry,self.plan,panels)

    def run_admit(self,rows=None,**kwargs):
        return evaluate(self.registry,self.plan,self.rows if rows is None else tuple(rows),**kwargs)

    def assert_rejected(self,rows=None,**kwargs):
        result=self.run_admit(rows,**kwargs)
        self.assertEqual(result.status,"unsupported")
        self.assertFalse(result.causally_certified)
        self.assertFalse(result.forced)
        return result

    def alter(self,index,changes):
        rows=list(self.rows[:-1])
        old=rows[index]
        body=json.loads(old.payload)
        body.update(changes)
        rows[index]=signed(self.registry,self.plan,old.role,old.site,old.block,old.id,body)
        return add_review(self.registry,self.plan,rows)

    def test_valid_conditional_and_replay(self):
        q=self.run_admit()
        self.assertEqual(q.status,"model_conditional_complete")
        self.assertEqual(q.forced,("x",))
        self.assertEqual(q.ruled_out,("y",))
        self.assertFalse(q.causally_certified)
        self.assert_rejected(consumed_challenges=frozenset((q.consume_challenge,)))

    def test_forged_source_registry_or_content(self):
        self.assert_rejected(pinned_registry_hash="0"*64)
        self.assert_rejected(pinned_experiment_hash="0"*64)
        self.assert_rejected(pinned_registry_hash="é"*64)
        for row in (replace(self.rows[0],payload=b'{}'),replace(self.rows[0],mac=b'0'*32),
                    replace(self.rows[0],source="untrusted"),replace(self.rows[0],content_hash="é"*64),
                    replace(self.rows[0],scope=("other","paired-restoration","epoch","challenge"))):
            self.assert_rejected((row,*self.rows[1:]))
        collision=replace(self.registry[1],principal=self.registry[0].principal)
        with self.assertRaises(ValueError):
            registry_hash((self.registry[0],collision,*self.registry[2:]))
        dup=replace(self.registry[1],key=self.registry[0].key)
        with self.assertRaises(ValueError):
            registry_hash((self.registry[0],dup,*self.registry[2:]))

    def test_stale_and_future_with_valid_mac(self):
        self.assert_rejected(now=201)
        self.assert_rejected(now=149)
        old=self.rows[0]
        modified=replace(old,issued=99)
        modified=replace(modified,mac=hmac.digest(self.registry[0].key,_auth_bytes(modified),"sha256"))
        self.assert_rejected((modified,*self.rows[1:]))
        with self.assertRaises(ValueError):
            experiment_hash(replace(self.plan,blocks=(("a",100,120),("b",110,130))))
        # Replay cannot be enabled by simply swapping the challenge or epoch on the caller's pre-enrolled plan.
        newer=replace(self.plan,challenge="new")
        self.assert_rejected(experiment=newer,pinned_experiment_hash=experiment_hash(newer))

    def test_exact_pair_scope_manifest_and_provenance(self):
        self.assert_rejected(self.rows[:-1])
        self.assert_rejected((self.rows[0],self.rows[0],*self.rows[2:]))
        self.assert_rejected(self.alter(1,{"start":101}))
        self.assert_rejected(self.alter(2,{"target":"other:target"}))
        self.assert_rejected(self.alter(3,{"operation":"other:operator"}))
        self.assert_rejected(self.alter(3,{"common_restore":[1,4]}))
        self.assert_rejected(self.alter(3,{"coverage":"unobserved"}))
        self.assert_rejected((*self.alter(0,{"before":8})[:-1],self.rows[-1]))

    def test_authenticated_control_contradiction_and_incomplete_search(self):
        self.assert_rejected(self.alter(3,{"common_sham":[-2,-2]}))
        self.assert_rejected(self.alter(3,{"common_restore":[-3,-3]}))
        self.assert_rejected(self.alter(3,{"local_residual":[5,5]}))
        self.assert_rejected(state_limit=1)

    def test_reproduced_hidden_cointervention(self):
        report=redteam()
        old=report["hostile_unbounded"]
        self.assertEqual(old["old_wrong_complete"],92)
        self.assertEqual(old["honest_unsupported"],96)
        self.assertEqual(old["unknown_unsupported"],96)
        self.assertGreater(old["hidden_wrong_complete"],0)
        self.assertEqual(old["hidden_causally_certified"],0)
        self.assertFalse(self.run_admit().causally_certified)


if __name__=="__main__":
    unittest.main()
