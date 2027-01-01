from dataclasses import replace
import unittest

from scripts.genesis24_quorum import policy_hash
from scripts.genesis24_quorum_lab import fixture, assemble, evaluate, run, review


class QuorumTests(unittest.TestCase):
    def setUp(self):
        self.keys,self.registry,self.plan,self.policy=fixture()

    def panel(self,bad=0,unmodeled=False,unknown=False):
        panels=[]
        for b,_,_ in self.plan.blocks:
            for s in self.plan.sites:
                residual=4 if unmodeled and s=="x" else 0
                reports={o:([0,0],[0,0],[residual,residual],[0,0]) for o in self.policy.observers}
                for o in self.policy.observers[:bad]:
                    reports[o]=None if unknown else ([0,0],[0,0],[0,0] if unmodeled else [9,9],[0,0])
                panels.append((s,b,(3 if s=="y" else 0)+residual,0,reports))
        return assemble(self.keys,self.registry,self.plan,self.policy,panels)

    def run_panel(self,panel,**overrides):
        return run(self.registry,self.plan,self.policy,panel,**overrides)

    def test_one_outlier_no_truth_loss(self):
        panel=self.panel(1)
        q=self.run_panel(panel)
        self.assertEqual(q.status,"model_conditional_complete")
        self.assertEqual(q.forced,("y",))
        self.assertFalse(q.causally_certified)
        naive=replace(self.policy,max_corrupt=0)
        self.assertEqual(run(self.registry,self.plan,naive,review(self.keys,self.plan,naive,panel[:-1])).status,"unsupported")

    def test_union_never_uses_a_liar_to_narrow_honest_uncertainty(self):
        keys,registry,plan,policy=fixture(n=3,f=1)
        panels=[]
        for b,_,_ in plan.blocks:
            for site in plan.sites:
                reports={o:([0,0],[0,0],[0,3] if site=="x" else [0,0],[0,0]) for o in policy.observers}
                if site=="x":
                    # Two honest independent but broad intervals contain actual
                    # residual 0; the malicious third claims it is exactly 3.
                    reports[policy.observers[-1]]=([0,0],[0,0],[3,3],[0,0])
                panels.append((site,b,3 if site=="x" else 0,0,reports))
        receipts=assemble(keys,registry,plan,policy,panels)
        robust=run(registry,plan,policy,receipts)
        self.assertEqual(robust.status,"model_conditional_partial")
        self.assertEqual(robust.possible,("x",))
        self.assertFalse(robust.forced)
        naive=replace(policy,max_corrupt=0)
        unanimous=run(registry,plan,naive,review(keys,plan,naive,receipts[:-1]))
        self.assertEqual(unanimous.status,"model_conditional_complete")
        self.assertEqual(unanimous.ruled_out,("x","y"))

    def test_unsupported_bounds_and_over_budget(self):
        self.assertEqual(self.run_panel(self.panel(1,unmodeled=True)).status,"unsupported")
        unknown=replace(self.policy,residual_blind=None)
        self.assertEqual(run(self.registry,self.plan,unknown,self.panel()).detail,"uncalibrated_blind_spot")
        self.assertEqual(self.run_panel(self.panel(),state_limit=1).detail,"quorum_projection_incomplete")
        self.assertEqual(self.run_panel(self.panel(1,unknown=True)).forced,("y",))
        self.assertEqual(self.run_panel(self.panel(5,unknown=True)).status,"unsupported")

    def test_calibrated_blind_spot_widens_even_unanimous_measurements(self):
        keys,registry,plan,policy=fixture(blind=1)
        cells=[]
        for b,_,_ in plan.blocks:
            for site in plan.sites:
                reports={o:([0,0],[0,0],[0,0],[0,0]) for o in policy.observers}
                # Actual physical disturbance can be hidden within the calibrated
                # one-tick blind spot. All reporters see the same measured zeros.
                cells.append((site,b,1 if site=="x" else 7,0,reports))
        q=run(registry,plan,policy,assemble(keys,registry,plan,policy,cells))
        self.assertEqual(q.status,"model_conditional_partial")
        self.assertEqual(q.forced,("y",))
        self.assertEqual(q.possible,("x","y"))
        self.assertFalse(q.causally_certified)

    def test_more_than_f_collude_stays_conditional(self):
        q=self.run_panel(self.panel(4,unmodeled=True))
        self.assertEqual(q.status,"model_conditional_complete")
        self.assertEqual(q.forced,("x","y"))
        self.assertFalse(q.causally_certified)

    def test_quorum_scope_and_lifecycle(self):
        panel=self.panel()
        q=self.run_panel(panel)
        self.assertEqual(self.run_panel(panel,consumed_challenges=frozenset((q.consume_challenge,))).detail,"replayed_challenge")
        self.assertEqual(self.run_panel(panel,now=201).status,"unsupported")
        for row in (replace(panel[0],mac=b"0"*64),replace(panel[0],issued=160),
                    replace(panel[0],scope=("other",*panel[0].scope[1:])),
                    replace(panel[0],block="b2")):
            self.assertEqual(self.run_panel((row,*panel[1:])).status,"unsupported")
        self.assertEqual(self.run_panel((panel[0],panel[0],*panel[2:])).status,"unsupported")
        bad=replace(self.policy,max_corrupt=3)
        with self.assertRaises(ValueError): policy_hash(bad)

    def test_matched_results(self):
        report=evaluate()
        self.assertEqual(report["calibrated"]["robust_correct"],48)
        self.assertEqual(report["one_corrupt"]["robust_correct"],48)
        self.assertEqual(report["one_corrupt"]["unanimous_unsupported"],48)
        self.assertEqual(report["hidden_outside_one_corrupt"]["robust_unsupported"],48)
        self.assertEqual(report["hidden_outside_four_collude"]["robust_wrong"],48)
        self.assertEqual(sum(v["robust_certificate"] for v in report.values()),0)


if __name__=="__main__":
    unittest.main()
