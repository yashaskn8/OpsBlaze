"""Independent finite support and nuisance controls."""
from dataclasses import replace
from itertools import combinations, product
import random
import unittest

from scripts.genesis26_graph_evidence import Plan, ReadDesign, Response, plan_hash
from scripts.genesis26_graph_evidence_lab import project


def miniature(reads,nuisance=0):
    return Plan("t","e","ep","nonce","ticks",("a","b","y"),
                ((("a","y"),("b","y")),(("a","b"),("b","y"))),
                ("a","b"),2,(("x",10,20),),nuisance,tuple(reads),50,40)


def response(p,key,value):
    return Response((p.tenant,p.experiment,p.epoch,p.challenge),p.basis,key,"receipt-"+key,15,value,value)


def independent_oracle(p,rows):
    result=set()
    graph_ids=set()
    for gid,graph in enumerate(p.graphs):
        for k in range(p.max_active+1):
            for ss in combinations(p.candidates,k):
                for noises in product(range(-p.nuisance_bound,p.nuisance_bound+1),repeat=len(p.blocks)):
                    noise=dict(zip((b for b,_,_ in p.blocks),noises,strict=True))
                    okay=True
                    for row in rows:
                        d=next(x for x in p.designs if x.id==row.read_id)
                        # Exhaustive forward traversal from each restored root,
                        # independently from candidate reverse ancestor maps.
                        reached=set(ss)&set(d.restored)
                        for _ in p.nodes:
                            reached|={v for u,v in graph if u in reached}
                        values=(0,) if d.endpoint not in reached else (
                            range(-d.maximum_response,d.maximum_response+1) if d.direction==0 else
                            tuple(d.direction*x for x in range(d.minimum_response,d.maximum_response+1)))
                        if not any(row.lower<=s+noise[d.block]*d.loading+e<=row.upper
                                   for e in range(-d.error,d.error+1) for s in values):
                            okay=False
                            break
                    if okay:
                        result.add(ss);graph_ids.add(gid)
    return result,graph_ids


class GraphEvidenceTests(unittest.TestCase):
    def test_support_identified_graph_ambiguous(self):
        p=miniature((ReadDesign("a",("a",),"a","x",0,0,1,2,3),
                     ReadDesign("b",("b",),"b","x",0,0,1,2,3)))
        q=project(p,(response(p,"a",2),response(p,"b",0)),now=25)
        self.assertEqual(q.supports,(("a",),))
        self.assertEqual(q.compatible_graphs,(0,1))
        self.assertFalse(q.causal_certified)

    def test_do_not_assume_non_cancellation(self):
        p=miniature((ReadDesign("all",("a","b"),"y","x",0,0,0,0,None),))
        q=project(p,(response(p,"all",0),),now=25)
        self.assertEqual(set(q.supports),{(),("a",),("b",),("a","b")})
        self.assertEqual(len(q.ambiguity_witnesses),2)
        monotone=replace(p,designs=(ReadDesign("all",("a","b"),"y","x",0,0,1,2,4),))
        self.assertEqual(project(monotone,(response(monotone,"all",0),),now=25).supports,((),))

    def test_joint_nuisance_removes_spurious_alias(self):
        p=miniature((ReadDesign("a",("a",),"a","x",1,0,1,2,2),
                     ReadDesign("control",("b",),"a","x",1,0,0,0,4)),2)
        q=project(p,(response(p,"a",2),),now=25)
        self.assertIn((),q.supports)
        q=project(p,(response(p,"a",2),response(p,"control",0)),now=25)
        self.assertIn("a",q.forced_origins)
        self.assertNotIn((),q.supports)

    def test_guard_scope_grounding_and_work_limit(self):
        p=miniature((ReadDesign("a",("a",),"a","x",1,0,1,2,3),),1)
        row=response(p,"a",2)
        for kw in ({"grounded_family":False},{"grounded_restoration":False},{"grounded_bounds":False},
                   {"authenticated_inputs":False},{"pinned_plan_hash":"0"*64},{"work_limit":1}):
            self.assertFalse(project(p,(row,),now=25,**kw).supports)
        self.assertFalse(project(p,(row,),now=25,consumed_challenges=frozenset((row.scope,))).supports)
        self.assertFalse(project(p,(replace(row,captured=200),),now=25).supports)
        self.assertFalse(project(p,(row,row),now=25).supports)
        self.assertFalse(project(replace(p,nuisance_bound=None),(row,),now=25).supports)
        with self.assertRaises(ValueError):
            plan_hash(replace(p,graphs=((("a","b"),("b","a")),)))

    def test_random_exhaustive_oracle(self):
        rng=random.Random(26101)
        for i in range(100):
            designs=[]
            for j in range(3):
                mode=rng.choice((-1,0,1))
                designs.append(ReadDesign(str(j),rng.choice((("a",),("b",),("a","b"))),
                    rng.choice(("a","b","y")),"x",rng.randint(-1,1),rng.randint(0,1),mode,int(mode!=0),3))
            p=miniature(designs,1)
            rows=tuple(response(p,d.id,rng.randint(-4,4)) for d in p.designs)
            answer=project(p,rows,now=25)
            expected,graphs=independent_oracle(p,rows)
            self.assertEqual(set(answer.supports),expected)
            self.assertEqual(set(answer.compatible_graphs),graphs)
            self.assertFalse(answer.causal_certified)

    def test_budget_and_planned_scope(self):
        p=miniature((ReadDesign("pre",("a","b"),"y","x",0,0,1,2,2),
                     ReadDesign("target-a",("a",),"a","x",0,0,1,2,2,1,(0,1)),
                     ReadDesign("uninformative",("a","b"),"y","x",0,0,1,2,2,1,(0,1))))
        q=project(p,(response(p,"pre",2),),now=25,budget=1)
        self.assertEqual(q.next_read,"target-a")
        self.assertEqual(q.next_worst_supports,2)
        self.assertIsNone(project(p,(response(p,"pre",2),),now=25,budget=0).next_read)

if __name__=="__main__":
    unittest.main()
