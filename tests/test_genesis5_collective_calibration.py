from dataclasses import replace
from fractions import Fraction
import unittest

from scripts.genesis5_collective_calibration import (
    Capture, ConfirmedNormal, Design, qualify,
)


DESIGN = Design("a"*64, "source", "reference120s+decision60s", "both_observed")


def unit(i, score, design=DESIGN):
    return Capture(f"capture{i}", f"group{i}", i*10, i*10+1, score, design)


class TestGroupCalibration(unittest.TestCase):
    def setUp(self):
        self.norm = [ConfirmedNormal(unit(i,i/100), i*10+1) for i in range(19)]
        self.target = unit(100, .99)

    def check(self, query=None, archive=None):
        return qualify(query or self.target, self.norm if archive is None else archive,
                       review_id="human-or-custodian-review")

    def test_minimum_is_mathematical_not_a_promoted_success(self):
        self.assertEqual(self.check(archive=self.norm[:-1])["status"], "insufficient_independent_units")
        r = self.check()
        self.assertEqual((r["numerator"],r["denominator"],r["referral"]), (1,20,True))
        self.assertFalse(r["effect_authorized"])

    def test_exhaustive_rank_bound(self):
        for scale in (1,4):  # untied and clustered ties
            values = [(i//scale)/40 for i in range(40)]
            choices = []
            for j,v in enumerate(values):
                normals = [ConfirmedNormal(unit(i,x), i*10+1) for i,x in enumerate(values) if i != j]
                out = self.check(query=unit(100,v), archive=normals)
                choices.append(out["referral"])
            self.assertLessEqual(sum(choices),2)
            if scale == 1:
                self.assertEqual(sum(choices),2)

    def test_uncertain_inputs_never_improve_rank(self):
        first = self.norm[0]
        absent = ConfirmedNormal(replace(first.capture,score=None),first.adjudicated_at)
        r = self.check(archive=[absent,*self.norm[1:]])
        self.assertEqual((r["numerator"], r["referral"]), (2, False))
        self.assertEqual(self.check(query=replace(self.target,score=None))["status"], "missing_target_score")

    def test_fail_closed_on_postdecision_adjudication_or_different_design(self):
        first = self.norm[0]
        for bad in (replace(first,adjudicated_at=self.target.end),
                    replace(first,capture=replace(first.capture,
                            design=replace(DESIGN,availability_profile="partial_trace")))):
            self.assertIsNone(self.check(archive=[bad,*self.norm[1:]])["referral"])
        self.assertIsNone(qualify(self.target,self.norm)["referral"])

    def test_duplicate_unit_or_group_is_never_additional_support(self):
        for bad in (self.norm[0],replace(self.norm[0],capture=replace(self.norm[0].capture,
                capture_id="different")), ConfirmedNormal(self.target,self.target.end)):
            with self.assertRaises(ValueError):
                self.check(archive=[*self.norm,bad])

    def test_reject_bad_clock_and_rank(self):
        with self.assertRaises(ValueError):
            self.check(query=replace(self.target,score=float("nan")))
        with self.assertRaises(ValueError):
            self.check(archive=[replace(self.norm[0],adjudicated_at=-1)])
        with self.assertRaises(ValueError):
            qualify(self.target,self.norm,alpha=Fraction(0,1))
