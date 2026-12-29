"""Mechanism tests only. These engineered controls cannot establish prediction accuracy."""
import unittest
import numpy as np
from scripts import genesis5_collective_continuous as w


class TestContinuous(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(88132)
        f = self.rng.normal(size=(150,2))
        vol = f[:,0] + .02*f[:,1]
        archive = np.column_stack((f[:,0],np.zeros(150),vol,np.zeros(150)))
        self.model = w.fit_normals(archive,[f"id{i}" for i in range(len(archive))])

    def test_missing_capture_not_outage_or_zero_severity(self):
        a=np.tile([3,0,4,0,3,4],(180,1)).astype(float)
        a[120:,[0,1,4]]=np.nan
        x=w.contrasts(a[:120],a[120:])
        self.assertTrue(np.isnan(x[:2]).all())
        self.assertEqual(w.score(self.model,x),w.score(self.model,x,allowed=(2,3)))
        self.assertIsNone(w.score(self.model,np.full(4,np.nan)))

    def test_partial_identification(self):
        a=np.tile([5,0,0,0,1,0],(180,1)).astype(float)
        a[120:,1]=1
        self.assertEqual(w.contrasts(a[:120],a[120:])[1],0.)
        a[:,4]=5
        self.assertAlmostEqual(w.contrasts(a[:120],a[120:])[1], .2)

    def test_magnitude_not_rank_saturated(self):
        for a in (2.,4.,8.,16.):
            one=w.score(self.model,[a,np.nan,-a,np.nan])
            two=w.score(self.model,[2*a,np.nan,-2*a,np.nan])
            self.assertGreater(two,one)

    def test_against_flat_all_missingness_masks(self):
        for mask in w.masks():
            for _ in range(20):
                x = np.full(4,np.nan)
                x[list(mask)] = self.rng.normal(size=len(mask))
                self.assertAlmostEqual(w.score(self.model,x),w.score(self.model,x,"matched_single"),places=10)

    def test_covariance_innovation_distinguishes_shared_from_incompatible_loads(self):
        shared=w.score(self.model,[2.,np.nan,2.,np.nan])
        conflicting=w.score(self.model,[2.,np.nan,-2.,np.nan])
        self.assertGreater(conflicting,shared)

    def test_group_identity(self):
        with self.assertRaises(ValueError):
            w.fit_normals(np.zeros((32,4)),["same"]*32)
        with self.assertRaises(ValueError):
            w.fit_normals(np.full((32,4),np.inf),[str(i) for i in range(32)])
