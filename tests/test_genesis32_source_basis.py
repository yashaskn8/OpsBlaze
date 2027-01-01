"""Independent finite arithmetic oracle and contract guards for source-basis lab."""
from dataclasses import replace
from itertools import combinations,product
import random
import unittest

from scripts.genesis26_graph_evidence import Plan,ReadDesign,Response
from scripts.genesis32_source_basis import BasisPlan,BasisProbe,basis_hash,evaluate_basis


def profile():
    p=Plan("tenant","exp","epoch","challenge","contrast",("a","b","c"),
           ((('a','b'),('b','c')),(('a','c'),('b','c')),(('b','a'),('a','c'))),
           ("a","b"),1,(("b1",100,110),("b2",111,120)),1,
           (ReadDesign("init",("a","b"),"c","b1",1,1,cuts=(-4,-2,0,2,4)),
            ReadDesign("local",("a",),"a","b2",-1,1,cuts=(-4,-2,0,2,4)),
            ReadDesign("localb",("b",),"b","b1",1,0,cuts=(-3,0,3))),140,50)
    return BasisPlan(p,(-1,1),(-2,2),(
        BasisProbe("probe-a","a",4,"b","b1",1,1,1,(-8,-4,0,4,8)),
        BasisProbe("probe-b","b",-4,"a","b2",-1,0,1,(-8,-4,0,4,8)),
        BasisProbe("probe-c","b",4,"c","b2",1,1,1,(-8,-4,0,4,8))))


def run(p,rows,**kw):
    args=dict(plan=p,pinned_hash=basis_hash(p),responses=tuple(rows),now=125,
              consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
              grounded_restoration=True,grounded_bounds=True,grounded_persistence=True,
              grounded_source_contrast=True,budget=0,reads=0,target="joint")
    args.update(kw)
    return evaluate_basis(**args)


def complete_worlds(plan):
    p=plan.restoration
    for i,edges in enumerate(p.graphs):
        for weights in product(plan.gains,repeat=len(edges)):
            for k in range(p.max_active+1):
                for s in combinations(p.candidates,k):
                    for vals in product(plan.strengths,repeat=k):
                        for zs in product(range(-1,2),repeat=len(p.blocks)):
                            shifts=dict(zip(s,vals,strict=True))
                            values={}
                            for d in (*p.designs,*plan.probes):
                                initial={u:v for u,v in shifts.items()
                                         if isinstance(d,BasisProbe) or u in d.restored}
                                if isinstance(d,BasisProbe):
                                    initial[d.source]=initial.get(d.source,0)+d.amplitude
                                # Direct weighted path sum, no production solver helper.
                                current=initial
                                response=current.get(d.endpoint,0)
                                for _ in range(len(p.nodes)-1):
                                    nxt={}
                                    for (u,v),w in zip(edges,weights,strict=True):
                                        nxt[v]=nxt.get(v,0)+w*current.get(u,0)
                                    current=nxt
                                    response+=nxt.get(d.endpoint,0)
                                j=next(j for j,(name,_,_) in enumerate(p.blocks) if d.block==name)
                                values[d.id]=(response+d.loading*zs[j]-d.error,response+d.loading*zs[j]+d.error)
                            yield (i,s,values)


def row(p,d,lo,hi=None):
    m=p.restoration
    return Response((m.tenant,m.experiment,m.epoch,m.challenge),m.basis,d.id,"receipt-"+d.id,
                    next(a for b,a,_ in m.blocks if b==d.block),lo,lo if hi is None else hi)


class BasisTests(unittest.TestCase):
    def test_exact_joint_projection(self):
        p=profile(); worlds=tuple(complete_worlds(p)); rng=random.Random(3201)
        designs=(*p.restoration.designs,*p.probes)
        for _ in range(72):
            g,s,truth=rng.choice(worlds)
            rows=tuple(row(p,d,rng.randint(*truth[d.id])) for d in rng.sample(designs,rng.randrange(1,7)))
            expected=tuple(sorted({(i,support) for i,support,v in worlds if all(
                r.lower<=v[r.read_id][1] and r.upper>=v[r.read_id][0] for r in rows)}))
            q=run(p,rows)
            self.assertEqual(q.pairs,expected)
            self.assertIn((g,s),q.pairs)
            self.assertFalse(q.causal_certified)

    def test_contract_and_receipt_guards(self):
        p=profile(); d=p.probes[0]; r=row(p,d,4)
        # A false/unknown source excitation contract is not an observation.
        for x in (False,None,1):
            self.assertEqual(run(p,(r,),grounded_source_contrast=x).status,"unsupported_external_basis_contract")
        self.assertEqual(run(p,(r,),grounded_persistence=False).status,"unsupported_external_basis_contract")
        self.assertEqual(run(p,(r,),pinned_hash="f"*64).status,"unbound_basis_profile")
        self.assertEqual(run(p,(replace(r,captured=99),)).status,"scope_receipt_or_time_mismatch")
        self.assertEqual(run(p,(replace(r,scope=("wrong",*r.scope[1:])),)).status,"scope_receipt_or_time_mismatch")
        self.assertEqual(run(p,(r,r)).status,"scope_receipt_or_time_mismatch")
        self.assertEqual(run(p,(replace(r,lower=100,upper=100),)).status,"basis_model_contradicted")
        self.assertEqual(run(p,(),consumed_challenges=frozenset({r.scope})).status,"replayed_challenge")
        self.assertEqual(run(p,(),assignment_limit=1).status,"basis_assignments_incomplete")
        self.assertEqual(run(p,(),work_limit=1).status,"basis_projection_incomplete")
        self.assertFalse(run(p,(r,),budget=2,reads=2,world_limit=1).next_read)

    def test_optimal_worst_joint_policy_against_bruteforce(self):
        p=profile(); w=tuple(complete_worlds(p)); designs=(*p.restoration.designs,*p.probes)
        rng=random.Random(3207)
        def n_labels(worlds):
            return len({(g,s) for g,s,_ in worlds})
        def best(worlds,available,left):
            minimum=n_labels(worlds)
            if not left:
                return minimum
            for d in available:
                bins=((-100,*d.cuts),(*d.cuts,100))
                branches=[]
                for lo,hi in zip(*bins,strict=True):
                    child=tuple((g,s,v) for g,s,v in worlds if lo+1<=v[d.id][1] and hi>=v[d.id][0])
                    if child:
                        branches.append(best(child,tuple(x for x in available if x!=d),left-1))
                minimum=min(minimum,max(branches))
            return minimum
        for _ in range(12):
            truth=rng.choice(w)[2]
            d=designs[0]
            r=row(p,d,rng.randint(*truth[d.id]))
            current=tuple((g,s,v) for g,s,v in w if v[d.id][0]<=r.lower<=v[d.id][1])
            for menu in ("restoration","combined"):
                q=run(p,(r,),budget=2,reads=2,menu=menu)
                self.assertEqual(q.status,"model_conditional")
                available=tuple(d for d in designs[1:] if menu=="combined" or not isinstance(d,BasisProbe))
                self.assertEqual(q.worst_labels,best(current,available,2))
                self.assertFalse(q.causal_certified)


if __name__=="__main__":
    unittest.main()
