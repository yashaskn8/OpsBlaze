import unittest
from dataclasses import replace
from itertools import product
from scripts.genesis19_route_acquisition import PathRead
from scripts.genesis20_joint_routes import choose_joint_path
from scripts.genesis20_route_design import design_path
from scripts.genesis20_restoration import PairedReading, assess_local_effects

OPTS = dict(minimum_effect=1, maximum_effect=3, max_faults=1, intercept_limit=2,
            hypothesis_budget=12, measurement_error=0, basis="unit-x", menu_basis="unit-x")


class JointCases(unittest.TestCase):
    def test_alias_is_an_abstention(self):
        q = choose_joint_path(((1,1),), (2,), (2,), (PathRead("copy",1,(1,1),(1,2)),),
                              reads=2,budget=2,**OPTS)
        self.assertGreater(len(q.feasible),1)
        self.assertIsNone(q.next_probe)

    def test_evidence_path_not_truth(self):
        permitted = (PathRead("same",1,(1,1),(1,2)),PathRead("unit",1,(1,0),(1,2)))
        self.assertEqual(design_path(((1,1),),(2,),(2,),permitted,**OPTS),permitted[1])
        self.assertIsNone(design_path(((1,1),),(2,),(2,),(),**OPTS))

    def test_no_complete_support_from_partial_enumeration(self):
        opts = dict(OPTS,hypothesis_budget=1)
        q = choose_joint_path(((1,1),),(2,),(2,),(),reads=2,budget=4,**opts)
        self.assertEqual(q.status,"incomplete")
        self.assertFalse(q.feasible)
        self.assertIsNone(q.next_probe)

    def test_inconsistent_and_invalid(self):
        q = choose_joint_path(((1,1),),(99,),(99,),(),reads=2,budget=4,**OPTS)
        self.assertEqual(q.status,"inconsistent")
        with self.assertRaises(ValueError):
            choose_joint_path(((1,1),),(2,),(2,),(),reads=2,budget=4,**dict(OPTS,menu_basis="wrong"))
        with self.assertRaises(ValueError):
            choose_joint_path(((1,1),),(2,),(2,),(PathRead("bad",1,(0,2),(0,1)),),reads=2,budget=4,**OPTS)

    def test_exact_joint_bound_against_independent_read_tree(self):
        # Independent mini-oracle, no marginal planner, fitted support helper or future labels.
        menu=tuple(PathRead(str(i),1,tuple(int(j==i) for j in range(3)),(0,1,2)) for i in range(3))
        worlds=[(s,v,drift) for s in (-1,0,1,2) for v in ((0,) if s==-1 else (1,2,3))
                for drift in (0,1,2) if 1<=v+drift<=3]
        def solve(ws,ids,depth):
            size=len({w[0] for w in ws})
            if not depth or not ids: return size
            best=size
            for i in ids:
                groups={}
                for w in ws:
                    s,v,d=w
                    y=d+int(s==i)*v
                    b=min(3,y)
                    groups.setdefault(b,[]).append(w)
                best=min(best,max(solve(rows, ids-{i},depth-1) for rows in groups.values()))
            return best
        for depth in (0,1,2):
            q=choose_joint_path(((1,1,1),),(1,),(3,),menu,reads=depth,budget=depth,**OPTS)
            self.assertEqual(q.worst_labels,solve(worlds,set(range(3)),depth))


class PairedCases(unittest.TestCase):
    @staticmethod
    def rows(before=7,after=2):
        return tuple(PairedReading("a",b,b,before,after,4,4) for b in ("one","two"))

    def assess(self,rows,**opts):
        return assess_local_effects(("a",),("one","two"),rows,
                        **dict(dict(paired_error=1,effect_floor=3,matched_design_attested=True),**opts))

    def test_coincident_shared_jump_is_not_local_fault(self):
        self.assertEqual(self.assess(self.rows(81,81)).ruled_out,("a",))
        self.assertEqual(self.assess(self.rows(81,75)).forced,("a",))

    def test_bounds_not_point_estimates(self):
        rows=self.rows(1,0)
        answer=self.assess(rows,paired_error=2)
        self.assertEqual((answer.status,answer.forced,answer.possible),("partially_identified",(),("a",)))
        self.assertEqual(self.assess(rows,paired_error=0).status,"inconsistent_effect_contract")

    def test_inconsistent_blocks_and_shams_block(self):
        r1,r2=self.rows()
        self.assertEqual(self.assess((r1,replace(r2,after=20))).status,"inconsistent_paired_observations")
        self.assertEqual(self.assess((r1,replace(r2,sham_after=-40))).status,"failed_negative_control")

    def test_lineage_missing_and_reused(self):
        r1,r2=self.rows()
        self.assertEqual(self.assess((r1,)).status,"incomplete_paired_panel")
        with self.assertRaises(ValueError): self.assess((r1,replace(r2,pair_id=r1.pair_id)))
        self.assertEqual(self.assess((r1,r2),matched_design_attested=False).status,"unverified_pairing_or_design")

    def test_integer_contract_exhaustive(self):
        for floor,e in product((1,2,5),(0,1,2)):
            for truth in range(-6,7):
                if 0<abs(truth)<floor: continue
                for n1,n2 in product(range(-e,e+1),repeat=2):
                    one,two=self.rows(truth+n1,0)
                    result=self.assess((one,replace(two,before=truth+n2)),paired_error=e,effect_floor=floor)
                    self.assertFalse(result.forced and truth==0)
                    self.assertFalse(result.ruled_out and truth!=0)
                    self.assertIn(result.status,("partially_identified","conditional_local_support"))


if __name__=="__main__":
    unittest.main()
