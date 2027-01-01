"""Tie-first isotonic fit reproduces constant fitted block values at training knots."""
from dataclasses import asdict
import random
import unittest

from backend.investigator.calibration import IsotonicCalibrator, fit_isotonic
from test_genesis25_calibration_ties import exhaustive_fit


def clip(p):
    return max(1e-6,min(1-1e-6,float(p)))


class IsotonicEndpoints(unittest.TestCase):
    def test_explicit_midpoint_failure(self):
        xs=(0.,)*10+(1.,)*10+(2.,)*10
        ys=(1,)*10+(0,)*10+(1,)*10
        model=fit_isotonic(xs,ys)
        self.assertEqual(model.xs,(0.,1.,2.))
        self.assertEqual(model.ys,(.5,.5,1.))
        self.assertEqual(model.predict(0.),.5)
        self.assertEqual(model.predict(.5),.5)
        self.assertEqual(model.predict(1.),.5)
        self.assertEqual(model.predict(1.5),.75)
        self.assertEqual(model.predict(2.),1-1e-6)
        self.assertEqual(model.predict(-4.),.5)
        self.assertEqual(model.predict(4.),1-1e-6)

    def test_hundred_grid_exact_training_knots(self):
        rng=random.Random(25022)
        for _ in range(100):
            xs=tuple(float(x) for x in range(5) for _ in range(5))
            ys=tuple(rng.randint(0,1) for _ in xs)
            self.assertEqual(len(set(ys)),2)
            truth=exhaustive_fit(tuple((x,y,1) for x,y in zip(xs,ys,strict=True)))
            model=fit_isotonic(xs,ys)
            for x,y in truth.items():
                self.assertAlmostEqual(model.predict(x),clip(y),places=12)
            dense=[model.predict(i/10) for i in range(-10,51)]
            self.assertTrue(all(a<=b+1e-12 for a,b in zip(dense,dense[1:])))
            self.assertEqual(model.predict(-20),model.predict(0))
            self.assertEqual(model.predict(20),model.predict(4))

    def test_schema_and_existing_serialized_prediction_unchanged(self):
        legacy=IsotonicCalibrator(xs=(.5,2.),ys=(.5,1.),support_n=30,score_min=0.,score_max=2.)
        restored=IsotonicCalibrator(**asdict(legacy))
        self.assertEqual(restored.predict(1.),legacy.predict(1.))
        self.assertAlmostEqual(restored.predict(1.),2/3)
        trained=fit_isotonic((0.,)*10+(1.,)*10,(1,)*10+(0,)*10)
        self.assertEqual(set(asdict(trained)),set(asdict(legacy)))
        self.assertEqual(IsotonicCalibrator(**asdict(trained)).predict(0.5),0.5)

if __name__=="__main__":
    unittest.main()
