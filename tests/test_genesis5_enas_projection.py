import unittest

import numpy as np

from scripts.project_genesis5_enas import NAMES, WIDTH, _assemble, project_day


class EnASProjection(unittest.TestCase):
    def fixture(self):
        clock = np.array([0,1,2,3,4,5,6,7,8,9,330,331,332,333,334,335,336,337])
        bits = np.zeros((len(clock), WIDTH), np.uint8)
        bits[:,0] = np.arange(len(clock)) % 2
        bits[:,NAMES.index("LS3")] = [0,0,1,1,0,0,1,1,0,0,1,0,1,1,0,0,1,1]
        markers = np.zeros((len(clock), 3), np.uint8)
        return clock, bits, markers

    def test_marked_duplicate_rows_and_day_seed_cannot_enter_feature_clock(self):
        t,b,m=self.fixture()
        original=project_day(t,b,m)
        # A duplicate physical row with independently set marker.
        t=np.insert(t,4,3); b=np.insert(b,4,b[3],axis=0)
        m=np.insert(m,4,[0,1,0],axis=0)
        changed=project_day(t,b,m)
        x,k=_assemble([("a",original)])
        y,z=_assemble([("a",changed)])
        for field in x:
            np.testing.assert_array_equal(x[field],y[field])
        self.assertTrue(np.any(k[:,-1] != z[:,-1]))
        self.assertEqual(changed.marker_duplicate_rows,1)
        self.assertEqual(changed.times[0],0)
        self.assertEqual(changed.gap_count,1)

    def test_partial_and_cross_gap_markers_never_qualify_positive_complete_cycle(self):
        t,b,m=self.fixture()
        m[[0,9,10,17],0]=1
        projected=project_day(t,b,m)
        self.assertEqual(projected.unmapped_markers,4)
        self.assertEqual(sum(y for _,_,y in projected.cycles),0)
        self.assertEqual(len(projected.cycles),2)

    def test_sustained_markers_crossing_cycle_boundary_visible_to_custodian(self):
        t,b,m=self.fixture()
        m[4:9,2]=1
        d=project_day(t,b,m)
        self.assertGreater(d.labels_cross_cycle,0)
        self.assertEqual(sum(y for _,_,y in d.cycles),1)

    def test_clock_order_never_repaired(self):
        t,b,m=self.fixture()
        t[3]=-1
        with self.assertRaises(ValueError):
            project_day(t,b,m)
