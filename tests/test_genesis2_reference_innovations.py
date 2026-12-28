"""Development mechanics: partial observability and reference-matched sets."""

from unittest import TestCase

from scripts.genesis2_reference_innovations import infer_reference_sets


def phase(name,services, *, broken=(), cooccur=False, same_block=False):
    rows=[]
    for i in range(90):
        members=services if cooccur else [services[i%len(services)]]
        t=0.0 if same_block else float(5*i)
        for j,s in enumerate(members):
            # Genuine missing ancestor reference. No fabricated entry-span outcome.
            rows.append((f"{name}:{i}",f"span{j}","unobserved",s,"op",t,
                         500.0 if s in broken else 100.0,
                         "ERROR" if s in broken else "OK"))
    return rows


class ReferenceMechanics(TestCase):
    def test_partial_traces_can_support_distinct_local_witnesses(self):
        normal=phase("n",["a","b","c"])
        incident=phase("i",["a","b","c"],broken=["a","b"])
        out=infer_reference_sets(normal,incident,["a","b","c"])
        self.assertEqual(set(out["reference_joint_set"]["roots"]),{"a","b"})
        self.assertEqual(set(out["reference_independent_set"]["roots"]),{"a","b"})
        # No invented root or propagation edge crosses an unobserved parent.
        self.assertEqual(out["reference_joint_set"]["plausible_edges"],[])
        self.assertGreater(out["reference_joint_set"]["path_stops"]["missing_parent"],0)

    def test_equal_local_witness_trace_sets_are_ambiguous(self):
        normal=phase("n",["a","b"],cooccur=True)
        incident=phase("i",["a","b"],broken=["a","b"],cooccur=True)
        out=infer_reference_sets(normal,incident,["a","b"])
        self.assertTrue(out["reference_joint_set"]["ambiguous"])
        self.assertTrue(out["reference_joint_set"]["abstain"])
        self.assertEqual(out["reference_joint_set"]["roots"],[])

    def test_unknown_or_unmatched_normal_is_not_assumed_healthy(self):
        normal=[("n"+str(i),"s",None,"a","op",float(i),1.0,None) for i in range(6)]
        incident=phase("i",["a"],broken=["a"])
        out=infer_reference_sets(normal,incident,["a"])
        self.assertEqual(out["diagnostic"]["matched_strata"],0)
        self.assertTrue(out["reference_joint_set"]["abstain"])

    def test_many_requests_in_one_block_cannot_create_independent_support(self):
        normal=phase("n",["a"])
        incident=phase("i",["a"],broken=["a"],same_block=True)
        out=infer_reference_sets(normal,incident,["a"])
        self.assertEqual(out["diagnostic"]["matched_strata"],0)
        self.assertTrue(out["reference_independent_set"]["abstain"])

    def test_missing_changed_child_coverage_is_not_matched_as_same_stratum(self):
        normal=[]
        for i in range(90):
            tid=f"n:{i}"
            t=float(5*i)
            normal.extend([(tid,"a",None,"a","op",t,200.0,"OK"),
                           (tid,"b","a","b","op",t+.00001,100.0,"OK")])
        incident=phase("i",["a"],broken=["a"])
        out=infer_reference_sets(normal,incident,["a","b"])
        self.assertEqual(out["diagnostic"]["matched_strata"],0)
        self.assertTrue(out["reference_joint_set"]["abstain"])
