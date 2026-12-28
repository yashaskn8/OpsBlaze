"""Development-only mechanics/identifiability controls, not field accuracy."""

from unittest import TestCase

from scripts.genesis2_trace_sets import infer


def trace(index, phase, services, *, failed=(), long=False):
    """An observed request with complete parent links and neutral identities."""
    tid = f"{phase}:{index}"
    t = float(10 * index)
    duration = 2000.0 if long else 150.0
    rows = [(tid, "entry", None, "entry", "op", t, duration,
             "ERROR" if failed else "OK")]
    for n, svc in enumerate(services):
        rows.append((tid, f"child{n}", "entry", svc, "work", t+0.00001,
                     duration-20, "ERROR" if svc in failed else "OK"))
    return rows


class TraceSetContracts(TestCase):
    def test_independent_request_families_need_two_roots_without_root_count_input(self):
        normal, incident = [], []
        roles = ("a", "b", "c")
        for i in range(90):
            normal.extend(trace(i, "normal", [roles[i % 3]]))
        for i in range(12):
            svc = roles[i % 3]
            bad = svc in ("a", "b")
            incident.extend(trace(i, "incident", [svc], failed=[svc] if bad else [], long=bad))
        out = infer(normal, incident, ["entry", *roles])
        joint = out["joint_or_set"]
        self.assertEqual(set(joint["roots"]), {"a", "b"})
        self.assertFalse(joint["abstain"])
        self.assertEqual(set(joint["plausible_edges"]), {("a", "entry"), ("b", "entry")})
        self.assertEqual(out["diagnostic"]["normal_control_symptomatic"], 0)
        self.assertEqual(out["diagnostic"]["incident_classified"], 12)
        self.assertEqual(out["diagnostic"]["incident_symptomatic"], 8)

    def test_perfectly_coobserved_candidates_are_not_unique_complete_diagnosis(self):
        normal, incident = [], []
        for i in range(90):
            normal.extend(trace(i,"normal", ["a","b"] if i % 2 else ["c"]))
        for i in range(12):
            abnormal = bool(i % 2)
            incident.extend(trace(i,"incident", ["a","b"] if abnormal else ["c"],
                                  failed=["a","b"] if abnormal else [],long=abnormal))
        out = infer(normal, incident, ["entry","a","b","c"])
        joint = out["joint_or_set"]
        self.assertTrue(joint["ambiguous"])
        self.assertTrue(joint["abstain"])
        self.assertEqual(joint["roots"], [])
        self.assertIn(["a"], [alt["roots"] for alt in joint["alternatives"]])
        self.assertIn(["b"], [alt["roots"] for alt in joint["alternatives"]])
        self.assertTrue(out["spectrum_single"]["abstain"])

    def test_missing_status_and_reference_never_becomes_negative_symptom(self):
        normal = [("n","root",None,"entry","op",0.0,5.0,None)]
        incident = [("i","root",None,"entry","op",0.0,20.0,None)]
        out = infer(normal, incident, ["entry"])
        self.assertEqual(out["diagnostic"]["incident_classified"], 0)
        self.assertEqual(out["diagnostic"]["incident_unknown_symptoms"], 1)
        self.assertTrue(out["joint_or_set"]["abstain"])
        self.assertEqual(out["joint_or_set"]["roots"], [])

    def test_no_comparable_nonsymptom_request_does_not_manufacture_complete_set(self):
        normal = [r for i in range(90) for r in trace(i,"normal", ["a"])]
        incident = [r for i in range(12) for r in trace(i,"incident", ["a"],failed=["a"],long=True)]
        out = infer(normal, incident, ["entry","a"])
        self.assertEqual(out["diagnostic"]["comparable_endpoints"], 0)
        self.assertTrue(out["joint_or_set"]["abstain"])

    def test_unsupported_ancestor_stops_path_even_if_leaf_fails(self):
        normal = []
        incident = []
        for i in range(90):
            svc = "a" if i % 2 else "c"
            normal.extend(trace(i,"normal",[svc]))
        for i in range(12):
            if i % 2:
                t=float(10*i)
                tid=f"incident:{i}"
                incident.extend([(tid,"root",None,"entry","op",t,1000.0,"ERROR"),
                                 (tid,"middle","root","bridge","hop",t+.00001,100.0,"OK"),
                                 (tid,"leaf","middle","a","work",t+.00002,70.0,"ERROR")])
            else:
                incident.extend(trace(i,"incident",["c"]))
        out = infer(normal, incident, ["entry","bridge","a","c"])
        self.assertGreater(out["diagnostic"]["stopped_missing_or_contradictory_path_receipts"],0)
        self.assertNotIn(("a","bridge"),out["joint_or_set"]["plausible_edges"])

    def test_noncomparable_endpoint_cannot_supply_positive_support_blocks(self):
        from scripts.genesis2_trace_sets import RequestEvidence, select_sets
        examples = [
            RequestEvidence(("front","x"),0,True,frozenset({"one"}),frozenset({"one"}),{}),
            RequestEvidence(("front","x"),1,False,frozenset(),frozenset(),{}),
            RequestEvidence(("front","y"),2,True,frozenset({"one"}),frozenset({"one"}),{}),
        ]
        out=select_sets(examples,["one","two"])
        self.assertEqual(out["diagnostic"]["comparable_endpoints"],1)
        self.assertEqual(out["diagnostic"]["eligible_singletons"],0)
        self.assertTrue(out["joint_or_set"]["abstain"])

    def test_nonoverlapping_declared_parent_is_not_synchronous_membership(self):
        from backend.evaluation.observed_spans import observe_spans
        from scripts.genesis2_trace_sets import graph_context, reachable
        observed=observe_spans([
            ("trace","root",None,"x","op",0.0,100.0,"OK"),
            ("trace","child","root","y","op",1.0,100.0,"ERROR"),
        ])
        roots,children,_=graph_context(observed)
        self.assertEqual(observed.counts["nonoverlapping_parent_links"],1)
        self.assertEqual(reachable(roots["trace"],children),{("trace","root")})
