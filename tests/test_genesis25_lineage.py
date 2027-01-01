from dataclasses import replace
import unittest

from scripts.genesis25_lineage import Node, source_groups
from scripts.genesis25_lineage_lab import fixture, run, panel, flat_graph, evaluate


class LineageTests(unittest.TestCase):
    def test_transitive_shared_dependency(self):
        graph=(Node("up1",()),Node("up2",()),Node("up3",()),Node("a",("up1",)),
               Node("b",("up1","up2")),Node("c",("up2",)),Node("d",("up3",)))
        self.assertEqual(source_groups(graph,("a","b","c","d")),(("a","b","c"),("d",)))
        for broken in ((Node("a",("b",)),Node("b",("a",))), (Node("a",("missing",)),)):
            with self.assertRaises(ValueError): source_groups(broken,("a",))

    def test_duplicate_sources_cannot_create_quorum(self):
        p,_=fixture(group_sizes=(5,))
        records=panel(p,{(s,b):(0,0) for s in p.sites for b,_,_ in p.blocks},
                      {(o,s,b):(0,0) for o in p.observers for s in p.sites for b,_,_ in p.blocks})
        self.assertEqual(run(p,records).status,"insufficient_independent_failure_groups")
        self.assertEqual(run(p,records,grounded_provenance=False).status,"unsupported_external_provenance_or_calibration")

    def test_correlated_bias_beats_independent_cell_hull(self):
        p,_=fixture(bias=2)
        records=panel(p,{(s,b):(3,3) if s=="x" else (2,2) for s in p.sites for b,_,_ in p.blocks},
                      {(o,s,b):(0,0) for o in p.observers for s in p.sites for b,_,_ in p.blocks})
        self.assertEqual(run(p,records).forced,("x","y"))
        hull=run(p,records,exact=False)
        self.assertEqual(hull.forced,("x",))
        self.assertEqual(hull.possible,("x","y"))
        self.assertFalse(hull.causal_certified)
        self.assertEqual(run(p,records,state_limit=1).status,"group_projection_incomplete")

    def test_scope_identity_and_coverage(self):
        p,_=fixture()
        records=panel(p,{(s,b):(0,0) for s in p.sites for b,_,_ in p.blocks},
                        {(o,s,b):(0,0) for o in p.observers for s in p.sites for b,_,_ in p.blocks})
        obs,targets=records
        self.assertEqual(run(p,records).status,"model_conditional_complete")
        self.assertEqual(run(p,records,consumed=frozenset({("t","experiment","e","nonce")})).status,"replayed_challenge")
        self.assertEqual(run(p,records,now=50).status,"stale_or_future_experiment")
        self.assertEqual(run(p,records,pinned_lineage_hash="0"*64).status,"unbound_provenance_graph")
        self.assertEqual(run(p,records,authenticated_inputs=False).status,"unsupported_external_provenance_or_calibration")
        self.assertEqual(run(p,records,grounded_bias=False).status,"unsupported_external_provenance_or_calibration")
        for bad in ((replace(obs[0],scope=("other",*obs[0].scope[1:])),*obs[1:]),
                    (replace(obs[0],captured=500),*obs[1:]),(obs[0],obs[0],*obs[2:])):
            self.assertEqual(run(p,(bad,targets)).status,"scope_identity_or_time")
        unknown=tuple(replace(row,lower=None,upper=None) for row in obs)
        self.assertEqual(run(p,(unknown,targets)).status,"viable_group_subset_has_unknown_quantity")
        self.assertEqual(run(replace(p,bias_bound=None),records).status,"uncalibrated_shared_offset_or_blind_spot")

    def test_alias_ancestry_must_be_real_not_nominal(self):
        p,groups=fixture()
        diffs={(s,b):(3,3) if s=="x" else (0,0) for s in p.sites for b,_,_ in p.blocks}
        vals={(o,s,b):diffs[s,b] if o in groups[0] else (0,diffs[s,b][1])
              for o in p.observers for s in p.sites for b,_,_ in p.blocks}
        records=panel(p,diffs,vals)
        self.assertIn("x",run(p,records).possible)
        self.assertNotIn("x",run(flat_graph(p),records).possible)
        self.assertFalse(run(flat_graph(p),records).causal_certified)

    def test_matched_panels(self):
        report=evaluate()
        self.assertEqual(report["duplicate_majority_disjoint"]["graph_correct"],48)
        self.assertEqual(report["duplicate_majority_disjoint"]["flat_unsupported"],48)
        self.assertEqual(report["duplicate_majority_overlap"]["flat_wrong"],48)
        self.assertEqual(report["duplicate_majority_overlap"]["graph_truth_excluded"],0)
        self.assertEqual(report["two_groups_collude"]["graph_wrong"],48)
        self.assertEqual(report["correlated_calibration"]["graph_correct"],48)
        self.assertEqual(report["correlated_calibration"]["marginal_partial"],48)
        self.assertEqual(sum(x["graph_causal_certified"] for x in report.values()),0)


if __name__=="__main__":
    unittest.main()
