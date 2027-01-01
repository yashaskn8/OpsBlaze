"""Independent integer path oracle and measured-input contract guards."""
from dataclasses import replace
from itertools import product
import random
import unittest

from scripts.genesis33_transfer_matrix import TransferPlan,TransferObservation,evaluate_transfer,transfer_hash


def plan():
    return TransferPlan(("tenant","exp","epoch","challenge"),"read-basis",("a","b","c"),
                  ((),(('a','b'),),(('b','a'),),(('c','a'),('a','b')),
                   (('a','c'),('b','c')),(('c','a'),('c','b')),
                   (('b','a'),('c','b'),('c','a'))),(-2,-1,1,2),
                  ((2,1,0),(1,-2,1),(0,1,3)),((100,110),(111,120),(121,130)),150,50)


def simulator(p,g,w,u):
    edges=p.graphs[g];state=dict(zip(p.nodes,u,strict=True))
    # Recursive sum of all edge-labeled directed paths, independently of
    # inference's row equations, topological replay and rational inverse.
    def value(v):
        return state[v]+sum(weight*value(a) for (a,b),weight in zip(edges,w,strict=True) if b==v)
    return tuple(value(v) for v in p.nodes)


def measured(p,g,w,err,rng):
    result=[]
    for i,u in enumerate(p.stimuli):
        y=simulator(p,g,w,u)
        out=tuple((v+noise-err,v+noise+err) for v,noise in zip(y,(rng.randint(-err,err) for _ in y),strict=True))
        result.append(TransferObservation(p.scope,p.basis,i,"r"+str(i),p.windows[i][0],tuple((x,x) for x in u),out))
    return tuple(result)


def run(p,obs,**kw):
    args=dict(plan=p,pinned_hash=transfer_hash(p),observations=obs,now=140,consumed_challenges=frozenset(),
              authenticated_inputs=True,grounded_family=True,grounded_mechanisms=True,grounded_bounds=True,
              grounded_input_measurement=True)
    args.update(kw)
    return evaluate_transfer(**args)


class TransferTests(unittest.TestCase):
    def test_matched_exact_projection_oracle(self):
        p=plan();rng=random.Random(33101)
        for error in (0,1,2,4):
            for _ in range(20):
                i=rng.randrange(len(p.graphs));w=tuple(rng.choice(p.gains) for _ in p.graphs[i])
                obs=measured(p,i,w,error,rng)
                expected=[]
                for g,edges in enumerate(p.graphs):
                    for weights in product(p.gains,repeat=len(edges)):
                        if all(all(lo<=v<=hi for v,(lo,hi) in zip(simulator(p,g,weights,u),o.outputs,strict=True))
                               for u,o in zip(p.stimuli,obs,strict=True)):
                            expected.append((g,weights))
                expected=tuple(sorted(expected))
                for m in ("prune","exhaustive"):
                    q=run(p,obs,method=m)
                    self.assertEqual(q.assignments,expected)
                    self.assertIn((i,w),q.assignments)
                    self.assertFalse(q.causal_certified)

    def test_admission_fail_closed(self):
        p=plan();obs=measured(p,3,(1,-1),1,random.Random(0));first=obs[0]
        for v in (False,None,1):
            self.assertEqual(run(p,obs,grounded_input_measurement=v).status,"unsupported_external_transfer_contract")
        self.assertEqual(run(p,obs[:-1]).status,"incomplete_full_basis")
        self.assertEqual(run(p,(first,*obs[:-1])).status,"transfer_scope_receipt_or_interval_mismatch")
        self.assertEqual(run(p,(replace(first,captured=99),*obs[1:])).status,"transfer_scope_receipt_or_interval_mismatch")
        self.assertEqual(run(p,(replace(first,scope=("other",*first.scope[1:])),*obs[1:])).status,"transfer_scope_receipt_or_interval_mismatch")
        self.assertEqual(run(p,(replace(first,inputs=((1,2),*first.inputs[1:])),*obs[1:])).status,"uncertain_delivered_source_input")
        self.assertEqual(run(p,(replace(first,inputs=((0,0),*first.inputs[1:])),*obs[1:])).status,"delivered_source_input_disagrees")
        self.assertEqual(run(p,obs,pinned_hash="bad").status,"unbound_transfer_profile")
        self.assertEqual(run(p,obs,consumed_challenges=frozenset({p.scope})).status,"replayed_challenge")
        self.assertEqual(run(p,obs,now=151).status,"stale_or_future_transfer_windows")
        self.assertEqual(run(p,obs,assignment_limit=1).status,"transfer_assignments_incomplete")
        with self.assertRaises(ValueError):
            transfer_hash(replace(p,stimuli=(p.stimuli[0],)*len(p.nodes)))

    def test_falsely_attested_input_can_manufacture_wrong_conditional(self):
        # True B=0; actual source cross-coupled, while false input monitor
        # claims intended U. Outputs equal an alternative graph's transfer.
        p=TransferPlan(("t","e","ep","c"),"basis",("a","b"),((),(('a','b'),)),(1,),
                       ((4,0),(0,4)),((100,110),(111,120)),150,50)
        actual=((4,4),(0,4))
        truthful=tuple(TransferObservation(p.scope,p.basis,i,"r"+str(i),p.windows[i][0],
                                 tuple((v,v) for v in values),tuple((v,v) for v in values))
                       for i,values in enumerate(actual))
        self.assertEqual(run(p,truthful).status,"delivered_source_input_disagrees")
        false=tuple(replace(o,inputs=tuple((v,v) for v in p.stimuli[i])) for i,o in enumerate(truthful))
        wrong=run(p,false)
        self.assertEqual(wrong.graph_ids,(1,))
        self.assertFalse(wrong.causal_certified)
        self.assertEqual(run(p,false,grounded_input_measurement=False).status,"unsupported_external_transfer_contract")


if __name__=="__main__":
    unittest.main()
