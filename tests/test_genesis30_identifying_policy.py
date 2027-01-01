"""Independent explicit-outcome policy oracle, no production frontier helper."""
from fractions import Fraction
from itertools import combinations,product
import random
import unittest

from scripts.genesis26_graph_evidence import Plan,ReadDesign,plan_hash
from scripts.genesis30_identifying_policy import plan_identification


def model(rng):
    nodes=("a","b","y"); candidates=("a","b")
    graphs=((("a","y"),),(("b","y"),))
    menu=[]
    for i in range(3):
        direction=rng.choice((0,1,-1))
        menu.append(ReadDesign(str(i),rng.choice((("a",),("b",),("a","b"))),
              rng.choice(nodes),"r",rng.choice((-1,0,1)),rng.randint(0,1),
              direction,int(direction!=0),2,1,(0,1)))
    return Plan("t","e","epoch","nonce","same",nodes,graphs,candidates,1,(("r",10,20),),1,tuple(menu),50,40)


def run(p,**overrides):
    return plan_identification(**dict(dict(plan=p,pinned_plan_hash=plan_hash(p),responses=(),now=25,
         consumed_challenges=frozenset(),authenticated_inputs=True,grounded_family=True,grounded_restoration=True,
         grounded_bounds=True,budget=2,reads=2),**overrides))


def brute(p,target):
    worlds=set()
    for gid,graph in enumerate(p.graphs):
        for k in range(p.max_active+1):
            for support in combinations(p.candidates,k):
                for nuisance in range(-p.nuisance_bound,p.nuisance_bound+1):
                    signature=[]
                    for d in p.designs:
                        reachable=set(support)&set(d.restored)
                        for _ in p.nodes:
                            reachable|={v for u,v in graph if u in reachable}
                        if d.endpoint not in reachable:
                            signal=(0,)
                        elif d.direction==0:
                            signal=range(-d.maximum_response,d.maximum_response+1)
                        else:
                            signal=tuple(d.direction*x for x in range(d.minimum_response,d.maximum_response+1))
                        bins={sum(x>cut for cut in d.cuts) for s in signal for error in range(-d.error,d.error+1)
                              for x in (s+d.loading*nuisance+error,)}
                        signature.append(frozenset(bins))
                    worlds.add((support if target=="support" else gid,tuple(signature)))
    worlds=list(worlds)
    labels=sorted({x[0] for x in worlds})
    full=set(range(len(worlds)))
    counts={label:sum(w[0]==label for w in worlds) for label in labels}
    def mass(state):
        return sum((Fraction(1,counts[worlds[i][0]]) for i in state),Fraction())
    def split(state,j):
        return [set(i for i in state if b in worlds[i][1][j]) for b in range(len(p.designs[j].cuts)+1)]
    def leaf(state):
        return state if len({worlds[i][0] for i in state})==1 else set()
    def leaf_size(state):
        return len({worlds[i][0] for i in state})
    def all_options(state,available,depth):
        solved=leaf(state)
        yield (solved,solved,leaf_size(state),0)
        if not depth: return
        for j in available:
            children=[x for x in split(state,j) if x]
            choices=[list(all_options(child,[k for k in available if k!=j],depth-1)) for child in children]
            for comb in product(*choices):
                guaranteed=set(state);possible=set();worst=0;cost=0
                for child,(g,p_mask,w,c) in zip(children,comb,strict=True):
                    guaranteed.intersection_update(g|(state-child));possible.update(p_mask)
                    worst=max(worst,w);cost=max(cost,c)
                yield guaranteed,possible,worst,1+cost
    best=min((-mass(g),-mass(possible),worst,cost) for g,possible,worst,cost in all_options(full,list(range(len(p.designs))),2))
    unavoidable=sum(any(world[0]!=other[0] and all(a&b for a,b in zip(world[1],other[1],strict=True))
                        for other in worlds) for world in worlds)
    return tuple(labels),best,len(worlds),unavoidable


class IdentifiabilityPolicyTests(unittest.TestCase):
    def test_full_brute_frontiers(self):
        rng=random.Random(30301)
        for _ in range(12):
            p=model(rng)
            for target in ("support","graph"):
                labels,value,n,unavoidable=brute(p,target)
                q=run(p,target=target)
                self.assertEqual(q.status,"model_conditional")
                self.assertEqual(q.labels,labels)
                self.assertAlmostEqual(q.guaranteed_mass,float(-value[0]))
                self.assertAlmostEqual(q.possible_mass,float(-value[1]))
                self.assertEqual(q.worst_labels,value[2])
                self.assertEqual(q.cost,value[3])
                self.assertEqual(q.signature_count,n)
                self.assertEqual(q.unavoidable_signatures,unavoidable)
                self.assertFalse(q.causal_certified)

    def test_empty_support_no_guaranteed_graph(self):
        p=model(random.Random(30302))
        p=Plan(**{**{key:getattr(p,key) for key in p.__dataclass_fields__},"max_active":0})
        q=run(p,target="graph")
        self.assertEqual(q.labels,(0,1))
        self.assertEqual(q.guaranteed_mass,0.)
        self.assertEqual(q.possible_mass,0.)
        self.assertEqual(q.unavoidable_signatures,q.signature_count)
        self.assertIsNone(q.next_read)

    def test_limits_and_missing_contract(self):
        p=model(random.Random(30303))
        for kw in ({"world_limit":1},{"work_limit":1},{"grounded_bounds":False},{"grounded_family":False},
                   {"frontier_limit":0},{"reads":3},{"budget":-1},{"target":"wrong"}):
            q=run(p,**kw)
            self.assertIsNone(q.next_read)
            self.assertFalse(q.causal_certified)

if __name__=="__main__":
    unittest.main()
