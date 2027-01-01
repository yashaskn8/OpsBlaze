"""Independent explicit-nuisance assignment and exhaustive two-step policy oracle."""
from fractions import Fraction
from itertools import combinations, product
import math
import random
import unittest

from scripts.genesis26_graph_evidence import Plan, ReadDesign, Response, plan_hash
from scripts.genesis27_adaptive_evidence import plan_adaptive_evidence


def opts(p,rows,**kw):
    return dict(dict(plan=p,pinned_plan_hash=plan_hash(p),responses=rows,now=25,
                     consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,
                     grounded_restoration=True,grounded_bounds=True,budget=2,reads=2),**kw)


def independent(p,rows,reads,budget):
    """Brute point-nuisance worlds, forward reachability, fully enumerated response values."""
    specs={d.id:d for d in p.designs}
    block_ids=tuple(x[0] for x in p.blocks)
    def possible_values(world,key):
        g,s,noises=world
        d=specs[key]
        reached=set(s)&set(d.restored)
        for _ in p.nodes:
            reached|={v for u,v in p.graphs[g] if u in reached}
        if d.endpoint not in reached:
            signals=(0,)
        elif d.direction==0:
            signals=tuple(range(-d.maximum_response,d.maximum_response+1))
        else:
            signals=tuple(d.direction*x for x in range(d.minimum_response,d.maximum_response+1))
        offset=d.loading*noises[block_ids.index(d.block)]
        return {z+offset+err for z in signals for err in range(-d.error,d.error+1)}
    worlds=[]
    for g in range(len(p.graphs)):
        for k in range(min(p.max_active,len(p.candidates))+1):
            for s in combinations(p.candidates,k):
                for noises in product(range(-p.nuisance_bound,p.nuisance_bound+1),repeat=len(p.blocks)):
                    w=(g,s,noises)
                    if all(any(r.lower<=x<=r.upper for x in possible_values(w,r.read_id)) for r in rows):
                        worlds.append(w)
    labels=tuple(sorted({s for _,s,_ in worlds}))
    available=tuple(sorted(d.id for d in p.designs if d.cuts and d.id not in {r.read_id for r in rows}))
    def exhaustive(state,menu,left,money):
        n=len({s for _,s,_ in state})
        best=(n,Fraction(n),0,"",())
        if not left or n<=1:
            return best
        for key in menu:
            d=specs[key]
            if money<d.cost: continue
            parts=[]
            limits=(-math.inf,*d.cuts,math.inf)
            for a,z in zip(limits[:-1],limits[1:],strict=True):
                child=tuple(w for w in state if any(a<v<=z for v in possible_values(w,key)))
                if child:
                    parts.append((None if z==math.inf else z,child))
            options=tuple((upper,exhaustive(child,tuple(k for k in menu if k!=key),left-1,money-d.cost))
                          for upper,child in parts)
            if not options: continue
            score=(max(v[0] for _,v in options),sum((v[1] for _,v in options),Fraction())/len(options),
                   d.cost+max(v[2] for _,v in options),key,tuple((upper,v[3] or None) for upper,v in options))
            if score[:4]<best[:4]:
                best=score
        return best
    return labels,exhaustive(tuple(worlds),available,reads,budget)


def model(rng):
    candidates=("a","b","c"); nodes=(*candidates,"y")
    graph_pool=tuple((("a","y"),("b","y")) if i==0 else
               (("b","y"),("c","y")) for i in range(2))
    menu=[]
    for i in range(5):
        mode=rng.choice((0,1,-1))
        menu.append(ReadDesign(str(i),tuple(sorted(rng.sample(candidates,rng.randint(1,3)))),
                    rng.choice(nodes),"x",rng.randint(-1,1),rng.randint(0,1),mode,int(mode!=0),2,
                    rng.randint(1,2),(-1,0,1,2)))
    return Plan("t","e","ep","nonce","ticks",nodes,graph_pool,candidates,rng.randint(1,2),
                (("x",10,20),),rng.randint(0,1),tuple(menu),50,40)


class AdaptiveTests(unittest.TestCase):
    def test_against_explicit_world_oracle(self):
        rng=random.Random(27331)
        for i in range(32):
            p=model(rng)
            rows=(Response(("t","e","ep","nonce"),"ticks","0","r0",15,-1,1),) if i%2 else ()
            expected,sol=independent(p,rows,2,2)
            answer=plan_adaptive_evidence(**opts(p,rows))
            self.assertEqual(answer.feasible_supports,expected)
            if expected:
                self.assertEqual(answer.status,"model_conditional")
                self.assertEqual(answer.worst_supports,sol[0])
                self.assertAlmostEqual(answer.mean_supports,float(sol[1]))
                self.assertEqual(answer.worst_cost,sol[2])
                self.assertEqual(answer.next_read,sol[3] or None)
                self.assertEqual(answer.branch_policy,sol[4])
            self.assertFalse(answer.causal_certified)

    def test_one_read_and_replanning_respect_cost(self):
        p=model(random.Random(27001))
        rows=()
        for reads,budget in product((0,1,2),(0,1,2)):
            expected,sol=independent(p,rows,reads,budget)
            answer=plan_adaptive_evidence(**opts(p,rows,reads=reads,budget=budget))
            self.assertEqual(answer.feasible_supports,expected)
            self.assertEqual(answer.worst_supports,sol[0])
            self.assertEqual(answer.next_read,sol[3] or None)
            self.assertLessEqual(answer.worst_cost,budget)

    def test_missing_contract_and_budget_do_not_recommend(self):
        p=model(random.Random(27001))
        for kwargs in ({"grounded_family":False},{"grounded_restoration":False},
                       {"grounded_bounds":False},{"authenticated_inputs":False},
                       {"reads":3},{"budget":-1},{"work_limit":1}):
            answer=plan_adaptive_evidence(**opts(p,(),**kwargs))
            self.assertIsNone(answer.next_read)
            self.assertIsNone(answer.worst_supports)

    def test_shared_nuisance_cannot_be_multiplied_into_false_independence(self):
        p=Plan("t","e","ep","nonce","ticks",("a","b"),((),),("a",),1,
               (("x",10,20),),2,(
               ReadDesign("a",("a",),"a","x",1,0,1,2,2,1,(0,1,2)),
               ReadDesign("control",("a",),"b","x",1,0,0,0,2,1,(0,1,2))),50,40)
        answer=plan_adaptive_evidence(**opts(p,()))
        expected,sol=independent(p,(),2,2)
        self.assertEqual(answer.feasible_supports,expected)
        self.assertEqual(answer.worst_supports,sol[0])
        self.assertEqual(answer.branch_policy,sol[4])
        self.assertFalse(answer.causal_certified)


if __name__=="__main__":
    unittest.main()
