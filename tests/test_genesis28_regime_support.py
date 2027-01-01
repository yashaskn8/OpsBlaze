"""Exact finite oracle for shared vs independently refitted intervention regimes."""
from dataclasses import replace
from itertools import combinations,product
import random
import unittest

from scripts.genesis28_regime_support import Channel,Regime,Model,Readout,model_hash
from scripts.genesis28_regime_lab import run


def small():
    graphs=((("a","y"),),(("a","m"),("m","y")))
    return Model("lab","paired","epoch","nonce","ticks",("a","m","y"),graphs,("a","y"),
                (1,2),(1,2),2,(Regime("a",("a",),100,105,0,(Channel("y",0,0),)),
                Regime("both",("a","y"),110,115,0,(Channel("y",0,0),))),200,110)


def row(m,key,value,node="y"):
    r=next(x for x in m.regimes if x.id==key)
    return Readout((m.tenant,m.experiment,m.epoch,m.challenge),m.basis,key,node,"r-"+key+"-"+node,r.end,value,value)


def oracle(m,readouts):
    exact=set(); loose=set()
    for gid,graph in enumerate(m.graphs):
        for k in range(min(m.max_active,len(m.candidates))+1):
            for support in combinations(m.candidates,k):
                possible_regimes=set()
                for shift in product(m.strengths,repeat=len(support)):
                    persistent=dict(zip(support,shift,strict=True))
                    for gains in product(m.gains,repeat=len(graph)):
                        okay=set()
                        # Independent brute recursion and direct nuisance trials.
                        for r in m.regimes:
                            def value(v,regime=r,graph=graph,gg=gains,dd=persistent):
                                return (dd.get(v,0) if v in regime.restored else 0)+sum(
                                    gg[i]*value(u) for i,(u,z) in enumerate(graph) if z==v)
                            if any(all(
                                any(obs.lower<=value(c.node)+c.loading*b+error<=obs.upper
                                    for error in range(-c.error,c.error+1))
                                for c in r.channels for obs in readouts if (obs.regime,obs.node)==(r.id,c.node))
                                for b in range(-r.nuisance_bound,r.nuisance_bound+1)):
                                okay.add(r.id)
                        possible_regimes.update(okay)
                        if len(okay)==len(m.regimes):
                            exact.add((gid,support))
                if len(possible_regimes)==len(m.regimes):
                    loose.add((gid,support))
    return exact,loose


class StructuralRegimes(unittest.TestCase):
    def test_same_effect_support_identified_across_ambiguous_graphs(self):
        m=small()
        q=run(m,(row(m,"a",2),row(m,"both",2)))
        self.assertEqual(q.supports,(("a",),))
        self.assertEqual(q.independent_regime_supports,(("a",),("a","y")))
        self.assertEqual(q.graph_ids,(0,1))
        self.assertEqual(q.forced,("a",))
        self.assertFalse(q.causal_certified)

    def test_signed_cancellation_not_null(self):
        m=replace(small(),graphs=((("a","y"),),),gains=(1,),strengths=(-1,1))
        q=run(m,(row(m,"a",1),row(m,"both",0)))
        self.assertEqual(q.supports,(("a","y"),))
        self.assertEqual(q.witnesses[0].shifts,(("a",1),("y",-1)))

    def test_joint_contradiction_not_relaxed_certification(self):
        m=replace(small(),regimes=(small().regimes[0],replace(small().regimes[0],id="same",start=110,end=115)))
        q=run(m,(row(m,"a",1),row(m,"same",2)))
        self.assertEqual(q.status,"inconsistent_shared_structural_model")
        self.assertFalse(q.supports)
        self.assertTrue(q.independent_regime_supports)

    def test_shared_nuisance_in_same_regime(self):
        m=replace(small(),graphs=((("a","y"),),),gains=(1,),strengths=(2,),
                  regimes=(Regime("a",("a",),100,105,2,(Channel("y",0,1),Channel("m",0,1))),))
        q=run(m,(row(m,"a",2),))
        self.assertIn((),q.supports)
        q=run(m,(row(m,"a",2),row(m,"a",0,"m")))
        self.assertEqual(q.forced,("a",))

    def test_independent_random_bruteforce(self):
        rng=random.Random(28099)
        for i in range(64):
            base=small()
            m=replace(base,gains=(-1,1),strengths=(-1,1),regimes=tuple(
                replace(r,nuisance_bound=rng.randint(0,1),channels=(Channel("y",rng.randint(0,1),rng.randint(-1,1)),))
                for r in base.regimes))
            records=tuple(row(m,r.id,rng.randint(-3,3)) for r in m.regimes)
            exact,loose=oracle(m,records)
            q=run(m,records)
            self.assertEqual(set(q.supports),{s for _,s in exact})
            self.assertEqual(set(q.independent_regime_supports),{s for _,s in loose})
            self.assertEqual(set(q.graph_ids),{g for g,_ in exact})
            self.assertEqual(set(q.independent_graph_ids),{g for g,_ in loose})
            self.assertTrue(set(q.supports)<=set(q.independent_regime_supports))
            self.assertFalse(q.causal_certified)

    def test_exact_scope_bounds_and_work_guards(self):
        m=small(); records=(row(m,"a",1),)
        for kw in ({"grounded_family":False},{"grounded_mechanisms":False},{"grounded_grids":False},
                  {"authenticated_inputs":False},{"assignment_limit":1},{"now":201},
                  {"consumed_challenges":frozenset((records[0].scope,))},{"pinned_model_hash":"0"*64}):
            self.assertFalse(run(m,records,**kw).supports)
        self.assertFalse(run(m,(records[0],records[0])).supports)
        self.assertFalse(run(m,(replace(records[0],captured=999),)).supports)
        self.assertFalse(run(replace(m,regimes=(replace(m.regimes[0],nuisance_bound=None),*m.regimes[1:])),records).supports)
        with self.assertRaises(ValueError):
            model_hash(replace(m,graphs=((("a","y"),("y","a")),)))

if __name__=="__main__":
    unittest.main()
