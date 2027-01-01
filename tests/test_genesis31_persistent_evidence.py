from itertools import combinations,product
import random
import unittest

from scripts.genesis26_graph_evidence import Plan,ReadDesign,Response,plan_hash,project_graph_evidence
from scripts.genesis31_persistent_evidence import PersistentContract,contract_hash,persistent_evidence


def fixture():
    return Plan("t","e","ep","challenge","basis",("a","m","b"),
        ((("a","b"),),(("a","m"),("m","b"))),("a","b"),2,(("x",10,20),),1,
        (ReadDesign("first",("a",),"b","x",1,0,0,0,8,1,(-1,0,1,2)),
         ReadDesign("both",("a","b"),"b","x",1,0,0,0,8,1,(-1,0,1,2)),
         ReadDesign("control",("b",),"m","x",1,0,0,0,8,1,(-1,0,1,2))),50,40)


def row(p,key,v):
    return Response(("t","e","ep","challenge"),"basis",key,"r-"+key,15,v,v)


def opts(p,cc,rows):
    return dict(plan=p,pinned_plan_hash=plan_hash(p),contract=cc,pinned_contract_hash=contract_hash(cc),
                responses=rows,now=25,consumed_challenges=frozenset(),authenticated_inputs=True,
                grounded_family=True,grounded_restoration=True,grounded_bounds=True,grounded_persistence=True)


def brute(p,cc,rows):
    exact=set()
    for g,graph in enumerate(p.graphs):
        for k in range(p.max_active+1):
            for support in combinations(p.candidates,k):
                for delta in product(cc.strengths,repeat=k):
                    shifts=dict(zip(support,delta,strict=True))
                    for gains in product(cc.gains,repeat=len(graph)):
                        for noise in range(-p.nuisance_bound,p.nuisance_bound+1):
                            okay=True
                            for d in p.designs:
                                def effect(v,d=d,graph=graph,gains=gains,shifts=shifts):
                                    return (shifts.get(v,0) if v in d.restored else 0)+sum(
                                          gains[i]*effect(u) for i,(u,z) in enumerate(graph) if z==v)
                                signal=effect(d.endpoint)
                                if abs(signal)>d.maximum_response:
                                    okay=False;break
                                r=next((r for r in rows if r.read_id==d.id),None)
                                if r is not None and not any(r.lower<=signal+d.loading*noise+e<=r.upper
                                                             for e in range(-d.error,d.error+1)):
                                    okay=False;break
                            if okay:
                                exact.add((g,support))
    return exact


class PersistentTests(unittest.TestCase):
    def test_joint_strength_rules_out_extra_shift_not_graph(self):
        p=fixture();cc=PersistentContract(plan_hash(p),(1,),(1,2))
        rows=(row(p,"first",2),row(p,"both",2),row(p,"control",0))
        q=persistent_evidence(**opts(p,cc,rows))
        self.assertEqual(q.supports,(("a",),))
        self.assertEqual(q.graph_ids,(0,1))
        self.assertFalse(q.causal_certified)

    def test_exact_independent_signed_worlds(self):
        rng=random.Random(31031)
        p=fixture();cc=PersistentContract(plan_hash(p),(-1,1),(-2,-1,1,2))
        for _ in range(80):
            rows=tuple(row(p,d.id,rng.randint(-4,4)) for d in p.designs[:rng.randint(1,3)])
            exact=brute(p,cc,rows)
            q=persistent_evidence(**opts(p,cc,rows))
            self.assertEqual(set(q.supports),{s for _,s in exact})
            self.assertEqual(set(q.graph_ids),{g for g,_ in exact})
            b=project_graph_evidence(**{k:v for k,v in opts(p,cc,rows).items() if k not in
                 ("contract","pinned_contract_hash","grounded_persistence")})
            self.assertTrue(set(q.supports)<=set(b.supports))
            self.assertTrue(set(q.graph_ids)<=set(b.compatible_graphs))

    def test_contradicted_model_and_unknown_persistence(self):
        p=fixture();cc=PersistentContract(plan_hash(p),(1,),(1,2))
        data=opts(p,cc,(row(p,"first",7),row(p,"control",0)))
        self.assertEqual(persistent_evidence(**data).status,"persistent_model_contradicted")
        self.assertEqual(persistent_evidence(**dict(data,grounded_persistence=False)).status,"unsupported_persistent_response_contract")
        self.assertFalse(persistent_evidence(**dict(data,assignment_limit=1)).supports)
        self.assertFalse(persistent_evidence(**dict(data,pinned_contract_hash="x"*64)).supports)

if __name__=="__main__":
    unittest.main()
