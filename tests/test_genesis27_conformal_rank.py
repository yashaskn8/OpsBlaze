from fractions import Fraction
import json
import math
import unittest

from backend.investigator.calibration import (
    adaptive_conformal_threshold, conformal_threshold, group_conformal_thresholds,
)


class ConformalRank(unittest.TestCase):
    def test_order_statistic_exact_grid_and_infeasible_rank(self):
        for n in range(1,81):
            scores=[i+0.123456789 for i in reversed(range(n))]
            for alpha in (0.001,0.01,0.05,0.1,0.2,0.3,0.4,0.5,0.75,0.99):
                fraction=1-Fraction(str(alpha))
                rank=next(i for i in range(1,n+2) if Fraction(i,n+1)>=fraction)
                if rank>n:
                    with self.assertRaisesRegex(ValueError,"insufficient calibration support"):
                        conformal_threshold(scores,alpha=alpha)
                else:
                    self.assertEqual(conformal_threshold(scores,alpha=alpha),sorted(scores)[rank-1])

    def test_exact_decimal_boundary(self):
        scores=list(range(1,10))
        self.assertEqual(conformal_threshold(scores,alpha=.30),7)
        self.assertEqual(conformal_threshold(scores,alpha=.29999999999999993),8)
        self.assertEqual(conformal_threshold(scores,alpha=.1),9)
        with self.assertRaises(ValueError):
            conformal_threshold(scores,alpha=.09999999999999999)

    def test_exchangeable_rank_counterexample(self):
        # Held-out score uniformly chosen from six distinct values: using the
        # observed maximum of the other five attains 5/6, not nominal 95%.
        all_scores=tuple(range(6))
        old_hit=0
        for i,x in enumerate(all_scores):
            cal=all_scores[:i]+all_scores[i+1:]
            old_hit+=x<=max(cal)
            with self.assertRaises(ValueError):
                conformal_threshold(cal,alpha=.05)
        self.assertEqual(old_hit,5)

    def test_group_requires_real_domain_bound_and_preserves_precision(self):
        with self.assertRaises(ValueError): group_conformal_thresholds({"a":[.1,.2,.3]},alpha=.1)
        self.assertEqual(group_conformal_thresholds({"a":[.1,.2,.3]},alpha=.1,score_upper_bound=1.),{"a":1.})
        with self.assertRaises(ValueError): group_conformal_thresholds({"a":[.1,.5]},alpha=.1,score_upper_bound=.4)
        with self.assertRaises(ValueError): group_conformal_thresholds({"a":[.1,.2]},alpha=.1,score_upper_bound=math.inf)
        group={"a":[.123441]*9}
        self.assertEqual(group_conformal_thresholds(group,alpha=.1),{"a":.123441})
        self.assertEqual(json.dumps(group_conformal_thresholds(group,alpha=.1),allow_nan=False),'{"a": 0.123441}')

    def test_binary_probability_aci_full_support_and_input_guards(self):
        # No finite 95% order statistic through a nine-score calibration window.
        self.assertEqual(adaptive_conformal_threshold([0.]*10,[0]*5+[1]*5,alpha=.05,gamma=0.),(1.,1.))
        for sc,y in (([-.1]*10,[0]*10),([1.1]*10,[0]*10),([math.nan]*10,[0]*10),([.4]*10,[.2]*10)):
            with self.assertRaises(ValueError): adaptive_conformal_threshold(sc,y,alpha=.1)
        with self.assertRaises(ValueError): conformal_threshold([.1,math.inf],alpha=.5)
        with self.assertRaises(ValueError): conformal_threshold([.1,math.nan],alpha=.5)
        with self.assertRaises(ValueError): adaptive_conformal_threshold([.4]*10,[1]*10,gamma=math.nan)

if __name__=="__main__":
    unittest.main()
