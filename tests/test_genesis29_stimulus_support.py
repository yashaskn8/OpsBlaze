from dataclasses import replace
import unittest

from scripts.genesis28_regime_support import Channel,Regime,Model,Readout
from scripts.genesis29_stimulus_support import Stimulus,CalibratedPlan,calibrated_hash
from scripts.genesis29_stimulus_lab import run


def fixture():
    m=Model("lab","paired","epoch","nonce","ticks",("a","m","y"),
        ((("a","m"),("m","y")),(("a","m"),("m","y"),("a","y"))),
        ("a","y"),(-1,1,2),(1,2),2,
        (Regime("r",("a",),100,105,0,(Channel("y",0,0),)),
         Regime("both",("a","y"),110,115,0,(Channel("y",0,0),))),200,110)
    stimuli=(Stimulus("sa",(("a",1),),140,145,0,(Channel("m",0,0),Channel("y",0,0))),
             Stimulus("sm",(("m",1),),150,155,0,(Channel("y",0,0),)))
    return CalibratedPlan(m,stimuli)


def rows(p):
    all_r=(*p.restoration.regimes,*p.stimuli)
    return tuple(Readout(("lab","paired","epoch","nonce"),"ticks",r.id,c.node,r.id+c.node,r.end,1,1)
                 for r in all_r for c in r.channels)


class KnownStimulusTests(unittest.TestCase):
    def test_stimulus_graph_identification_requires_shared_gains(self):
        p=fixture()
        answer=run(p,rows(p))
        self.assertEqual(answer.graph_ids,(0,))
        self.assertEqual(answer.independent_graph_ids,(0,1))
        self.assertEqual(answer.supports,(("a",),))
        self.assertTrue(set(answer.supports)<=set(answer.independent_regime_supports))
        self.assertFalse(answer.causal_certified)
        # The result arises from externally known inputs even on a healthy
        # local path; it is not dependent on knowing the hidden support label.

    def test_missing_stimulus_and_unknown_contract_withhold(self):
        p=fixture(); observed=rows(p)
        self.assertEqual(run(p,tuple(r for r in observed if r.regime!="sm")).status,"unobserved_known_stimulus")
        self.assertFalse(run(p,observed,grounded_stimuli=False).supports)
        self.assertFalse(run(p,observed,pinned_plan_hash="0"*64).supports)
        self.assertFalse(run(p,observed,assignment_limit=1).supports)
        self.assertFalse(run(p,observed,consumed_challenges=frozenset((observed[0].scope,))).supports)
        self.assertFalse(run(p,(replace(observed[0],captured=999),*observed[1:])).supports)
        with self.assertRaises(ValueError):
            calibrated_hash(replace(p,stimuli=(replace(p.stimuli[0],start=110),p.stimuli[1])))

    def test_graph_identified_and_support_absent_for_healthy_case(self):
        p=fixture(); observed=tuple(replace(r,lower=0,upper=0) if r.regime in {"r","both"} else r for r in rows(p))
        answer=run(p,observed)
        self.assertEqual(answer.graph_ids,(0,))
        self.assertEqual(answer.supports,((),))
        self.assertFalse(answer.causal_certified)


if __name__=="__main__":
    unittest.main()
