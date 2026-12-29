"""Falsification and guard tests. No benchmark or protected labels."""
import unittest

import numpy as np

from backend.evaluation.causal_streaming import CausalResidualDetector
from backend.evaluation.multivariate_residual import scalar_bridge
from backend.evaluation.sparse_support_bridge import CalibratedBridge, Reference


def groups(seed=4, variable=True):
    rng = np.random.default_rng(seed)
    data = [rng.normal(size=(100,4)) if variable else np.zeros((100,4)) for _ in range(3)]
    for a in data:
        a[:,1:] = 0
    return data


def model(variable=True, tol=None):
    ref = Reference.fit(groups(variable=variable),constant_tolerance=tol)
    return CalibratedBridge.calibrate(ref,groups(seed=9,variable=variable),block_size=10)


class FrozenSparseWitness(unittest.TestCase):
    def test_actual_incumbent_discards_singleton_at_all_tested_magnitudes(self):
        for amplitude in (.1,1.,10.,1e8):
            series = np.ones((240,4))
            series[96:,2] += amplitude
            self.assertTrue(np.equal(scalar_bridge(series),0.).all())
        # Matched dense control still identifies actual concurrent witnesses.
        dense=np.ones((240,4))
        dense[96:,1:3] += 10
        self.assertGreater(scalar_bridge(dense)[96],0.)

    def test_scalar_amplitude_saturation_and_frozen_numeric_ordering(self):
        detectors=[CausalResidualDetector() for _ in range(2)]
        for d in detectors:
            for _ in range(64):
                d.observe(0.)
        impulse=[d.observe(v)[0] for d,v in zip(detectors,[1.,1e20])]
        self.assertEqual(impulse,[25.,25.])
        br=model()
        query=np.zeros((3,4)); query[:,0]=[1.,10.,1e20]
        d=br.predict(query)
        self.assertTrue(np.all(np.diff(d.evidence[:,0])>0))
        self.assertTrue(np.equal(d.evidence[:,1],0).all())
        self.assertTrue(d.alert[-1,0] and d.alert[-1,1])
        self.assertFalse(d.alert[-1,2])

    def test_const_support_break_does_not_invent_dispersion_or_adapt(self):
        br=model(variable=False,tol=np.array([0.,.5,0.,0.]))
        q=np.zeros((4096,4));q[2:,1]=1.
        d=br.predict(q)
        self.assertFalse(d.alert[:2].any())
        self.assertTrue(d.alert[2:,0].all() and d.alert[2:,-1].all())
        self.assertTrue(np.equal(d.evidence[:,:2],0).all())
        self.assertTrue(np.equal(d.evidence[2:,-1],1).all())
        lower=q[:1].copy(); lower[0,1]=.5
        self.assertFalse(br.predict(lower).alert.any())

    def test_unknown_receipt_with_future_payload_never_influences_score(self):
        br=model()
        a=np.zeros((7,4)); b=a.copy()
        mask=np.ones(a.shape,bool); mask[3,2]=False
        b[3,2]=1e200
        da=br.predict(a,available=mask); db=br.predict(b,available=mask)
        np.testing.assert_array_equal(da.score,db.score)
        np.testing.assert_array_equal(da.alert,db.alert)
        self.assertFalse(da.assessable[3])
        self.assertTrue(np.isnan(da.score[3]))
        self.assertFalse(da.alert[3].any())
        with self.assertRaises(ValueError):
            br.predict(b)

    def test_finite_without_clipping_or_future_dependence(self):
        normal=[np.column_stack((np.linspace(0.,1e-300,80),np.zeros((80,1)))) for _ in range(3)]
        cal=[a.copy() for a in normal]
        br=CalibratedBridge.calibrate(Reference.fit(normal),cal,block_size=8)
        q=np.array([[0.,0.],[1e100,0.],[0.,2.]])
        d=br.predict(q)
        self.assertTrue(np.isfinite(d.score).all())
        self.assertGreater(d.evidence[1,0],100.)
        p=br.predict(q[:2])
        np.testing.assert_array_equal(d.score[:2],p.score)
        np.testing.assert_array_equal(d.alert[:2],p.alert)
        with self.assertRaises(ValueError):
            br.thresholds[0]=0.

    def test_channel_permutation_is_invariant_and_integer_identity_not_lost(self):
        data=groups()
        cal=groups(seed=12)
        ref=CalibratedBridge.calibrate(Reference.fit(data),cal,block_size=10)
        order=[2,0,3,1]
        perm=CalibratedBridge.calibrate(Reference.fit([x[:,order] for x in data]),
                                       [x[:,order] for x in cal],block_size=10)
        q=np.array([[4.,.1,0.,2.],[0.,0.,0.,0.]])
        np.testing.assert_allclose(ref.predict(q).score,perm.predict(q[:,order]).score)
        np.testing.assert_array_equal(ref.predict(q).alert,perm.predict(q[:,order]).alert)
        x=np.zeros((4,4),np.int64);x[0,0]=2**53+1
        with self.assertRaisesRegex(ValueError,"exactly representable"):
            ref.predict(x)

    def test_joint_block_calibration_preserves_boundaries_and_denominators(self):
        ref=Reference.fit(groups())
        panels=groups(seed=12)
        panels[0]=panels[0][:99]
        br=CalibratedBridge.calibrate(ref,panels,block_size=10)
        self.assertEqual((br.blocks,br.tail_rows),(29,9))
        for k in range(4):
            self.assertGreaterEqual(br.thresholds[k],0.)
        self.assertGreaterEqual(br.thresholds[0],max(br.thresholds[1:]))
        with self.assertRaises(ValueError):
            CalibratedBridge.calibrate(ref,panels,block_size=20)
        with self.assertRaises(ValueError):
            Reference.fit(panels[:2])
