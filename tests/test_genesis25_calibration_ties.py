"""Weighted and unweighted tied-score PAVA against an exhaustive partition oracle."""
from fractions import Fraction
from itertools import combinations, permutations
import math
import random
import unittest

from backend.investigator.calibration import (
    ShiftAwareVennAbersCalibrator, _pava_query_point, fit_isotonic,
    fit_shift_aware_venn_abers, fit_venn_abers,
)


def exhaustive_fit(rows):
    """All contiguous partitions of DISTINCT scores; no production PAVA loop."""
    scores=sorted({x for x,_,_ in rows})
    best=None
    fits=[]
    for k in range(len(scores)):
        for cuts in combinations(range(1,len(scores)),k):
            ends=(0,*cuts,len(scores))
            fitted={}
            previous=None
            for a,z in zip(ends[:-1],ends[1:],strict=True):
                current=scores[a:z]
                group=[(y,Fraction(w)) for x,y,w in rows if x in current]
                mean=sum(y*w for y,w in group)/sum(w for _,w in group)
                if previous is not None and mean<previous:
                    break
                fitted.update({x:mean for x in current})
                previous=mean
            else:
                loss=sum(Fraction(w)*(fitted[x]-y)**2 for x,y,w in rows)
                if best is None or loss<best:
                    best=loss
                    fits=[fitted]
                elif loss==best:
                    fits.append(fitted)
    assert fits and all(f==fits[0] for f in fits)
    return fits[0]


def oracle_query(rows,x,y):
    return exhaustive_fit((*rows,(x,y,1)))[x]


def weighted(rows):
    return ShiftAwareVennAbersCalibrator(
        tuple(x for x,_,_ in rows),tuple(y for _,y,_ in rows),
        tuple(float(w) for _,_,w in rows),len(rows),min(x for x,_,_ in rows),max(x for x,_,_ in rows))


class CalibrationTies(unittest.TestCase):
    def test_reproduced_tie_bug(self):
        xs=(0,)*10+(1,)*10
        ys=(0,)*6+(1,)*4+(0,)*2+(1,)*8
        iso=fit_isotonic(xs,ys)
        self.assertEqual(iso.xs,(0.,1.))
        self.assertEqual(iso.ys,(.4,.8))
        self.assertEqual(iso.predict(0),.4)
        self.assertEqual(iso.predict(1),.8)
        va=fit_venn_abers(xs,ys)
        point,lo,hi=va.predict_interval(1)
        self.assertAlmostEqual(lo,8/11)
        self.assertAlmostEqual(hi,9/11)
        self.assertAlmostEqual(point,0.75)
        engine=weighted(tuple((x,y,1) for x,y in zip(xs,ys,strict=True)))
        self.assertAlmostEqual(engine._wpava_query(1.,0),8/11)
        self.assertAlmostEqual(engine._wpava_query(1.,1),9/11)

    def test_all_permutations_against_exact_weighted_and_unweighted_oracle(self):
        # Every order of these tied groups, including weighted opposite labels.
        groups=(
            ((0,1,1),(1,0,1),(1,1,3),(1,1,2)),
            ((0,0,2),(0,1,1),(1,0,1),(1,1,4),(2,1,3)),
            ((0,1,2),(0,0,1),(1,0,1),(1,1,3),(2,0,2)),
        )
        for rows in groups:
            unweighted=tuple((x,y,1) for x,y,_ in rows)
            for x in (0.,.5,1.,1.5,2.):
                for y in (0,1):
                    expected=oracle_query(rows,x,y)
                    expected_unit=oracle_query(unweighted,x,y)
                    for order in set(permutations(rows)):
                        engine=weighted(order)
                        self.assertAlmostEqual(engine._wpava_query(x,y),float(expected),places=12)
                        self.assertAlmostEqual(_pava_query_point(tuple(a for a,_,_ in order),
                                                              tuple(b for _,b,_ in order),x,y),
                                            float(expected_unit),places=12)

    def test_unique_score_query_compatibility(self):
        rng=random.Random(20270101)
        for _ in range(64):
            rows=tuple((float(x),rng.randint(0,1),rng.randint(1,5)) for x in range(5))
            query=rng.choice((-.5,.5,1.5,2.5,3.5,4.5))
            for y in (0,1):
                self.assertAlmostEqual(weighted(rows)._wpava_query(query,y),float(oracle_query(rows,query,y)))
                unit=tuple((x,v,1) for x,v,_ in rows)
                self.assertAlmostEqual(_pava_query_point(tuple(x for x,_,_ in rows),tuple(v for _,v,_ in rows),query,y),
                                       float(oracle_query(unit,query,y)))

    def test_degenerate_and_fit_guards_unchanged(self):
        for fit in (fit_isotonic,fit_venn_abers,fit_shift_aware_venn_abers):
            for xs,ys in (((),()),((0.,),(0,)),((0.,)*20,(1,)*20)):
                with self.assertRaises(ValueError): fit(xs,ys)
        for y in (0,1):
            self.assertEqual(_pava_query_point((),(),0.,y),float(y))
            weighted_empty=ShiftAwareVennAbersCalibrator((),(),(),0,0.,0.)
            self.assertEqual(weighted_empty._wpava_query(0.,y),float(y))
        xs=(0.,)*20; ys=(0,1)*10
        self.assertEqual(fit_isotonic(xs,ys).ys,(.5,))
        point,lo,hi=fit_venn_abers(xs,ys).predict_interval(0)
        self.assertTrue(math.isclose(lo,10/21))
        self.assertTrue(math.isclose(hi,11/21))
        self.assertTrue(math.isclose(point,.5))

    def test_positive_monotonic_weighted_calibration(self):
        rng=random.Random(81)
        # Actual public weighted fit uses KDE-positive normalized weights.
        xs=tuple(rng.choice((0.,.25,.5,.75,1.)) for _ in range(120))
        ys=tuple(int(x>=.5) if rng.random()>.2 else int(x<.5) for x in xs)
        engine=fit_shift_aware_venn_abers(xs,ys,target_scores=tuple([.5,.75,1.]*20))
        for x in (0.,.25,.5,.75,1.):
            p0=engine._wpava_query(x,0); p1=engine._wpava_query(x,1)
            self.assertTrue(0<=p0<=p1<=1)


if __name__=="__main__":
    unittest.main()
