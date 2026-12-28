"""Mechanism controls for decoupled root-invariant path hypotheses."""

from unittest import TestCase

from backend.evaluation.observed_spans import observe_spans
from scripts.genesis2_path_reconstruction import (
    connected_edges,legacy_root_paths,reference_paths,same_root_output,
)
from tests.test_genesis2_trace_sets import trace


class DecoupledPathControls(TestCase):
    def test_path_output_cannot_change_incumbent_root_contract(self):
        base={"ranking":["a","b","x"],"roots":["a"],"abstain":False,"confidence":.72}
        out=same_root_output(base,[("a","x"),("b","x"),("x","y"),("q","z")],cpu_s=.1)
        for field in ("ranking","roots","abstain","confidence"):
            self.assertEqual(out[field],base[field])
        self.assertEqual(set(out["plausible_edges"]),{("a","x"),("x","y")})
        self.assertEqual(out["rejected_disconnected_edges"],2)
        self.assertFalse(out["path_abstain"])

    def test_no_path_when_incumbent_abstains(self):
        base={"ranking":["a","b"],"roots":[],"abstain":True,"confidence":.2}
        out=same_root_output(base,[("a","b")],cpu_s=.1)
        self.assertEqual(out["ranking"],base["ranking"])
        self.assertTrue(out["abstain"])
        self.assertTrue(out["path_abstain"])
        self.assertEqual(out["plausible_edges"],[])
        self.assertEqual(out["plausible_nodes"],[])

    def test_different_two_trace_witness_routes_cannot_connect_isolated_upper_edge(self):
        # An upper edge may meet a local witness count while no lower edge
        # reaches it after independent support filtering.
        self.assertEqual(connected_edges(["a"],[("x","y"),("y","z")]),[])
        self.assertEqual(connected_edges(["a"],[("a","x"),("x","y"),("y","a")]),
                         [("a","x"),("x","y"),("y","a")])

    def test_reference_paths_condition_only_on_predicted_root(self):
        normal=[]
        incident=[]
        roles=("a","b","c")
        for i in range(90):
            normal.extend(trace(i,"normal",[roles[i%3]]))
            role=roles[i%3]
            broken=role in ("a","b")
            incident.extend(trace(i,"incident",[role],failed=[role] if broken else [],long=broken))
        edges,details=reference_paths(["a"],observe_spans(normal),observe_spans(incident))
        self.assertEqual(details["strong_root_count"],1)
        self.assertIn(("a","entry"),edges)
        self.assertNotIn(("b","entry"),edges)

    def test_legacy_same_root_path_requires_observed_compatibility(self):
        scores={"a":4.0,"b":4.0,"c":4.0}
        self.assertEqual(legacy_root_paths(["a"],scores,{"a":0,"b":1,"c":2},
                                          [("b","a"),("c","b")]),
                         [("a","b"),("b","c")])
        self.assertEqual(legacy_root_paths(["a"],scores,{"a":10,"b":1,"c":2},
                                          [("b","a"),("c","b")]),[])
