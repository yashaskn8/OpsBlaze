"""Exercise the changed accounting and the real in-process HTTP serialization."""
import unittest

from scripts.genesis5_w3_reduction_receipt import direct, wire


class TestReductionQualification(unittest.TestCase):
    def test_no_baseline_not_success_and_ratio_math_preserved(self):
        for name, report in direct().items():
            with self.subTest(name=name):
                q=report["qualification"]
                if report["total_findings"]:
                    self.assertEqual(report["exposure_reduction_ratio"],0.)
                    self.assertTrue(q["arithmetic_ratio_defined"])
                    self.assertEqual(q["denominator_count"],report["total_findings"])
                    self.assertEqual(q["status"],"descriptive_only_no_independent_baseline")
                else:
                    self.assertIsNone(report["exposure_reduction_ratio"])
                    self.assertFalse(q["arithmetic_ratio_defined"])
                    self.assertEqual(q["denominator_count"],0)
                    self.assertEqual(q["status"],"undefined_no_admitted_findings")
                self.assertEqual(q["verified_numerator_count"],0)
                self.assertFalse(q["independent_baseline_available"])
                self.assertFalse(q["independent_verification_receipt_available"])
                self.assertFalse(q["qualified"])
                self.assertIsNone(report["verified_exposure_reduction_ratio"])
                self.assertFalse(report["remediation_verification_complete"])
                self.assertEqual(report["verified_remediated_findings"],0)
        self.assertEqual(direct()["current_affected_asserted_remediation"]["unresolved_remediation_findings"],1)
        self.assertEqual(direct()["corrected_with_asserted_remediation"]["total_findings"],0)

    def test_actual_route_schema_and_json_allow_null(self):
        rows=wire()
        for path, report in rows.items():
            with self.subTest(path=path):
                self.assertEqual(report["status"],200)
                self.assertEqual(report["schema"]["type"],"object")
                self.assertTrue(report["schema"]["additionalProperties"])
                body=report["wire_report"]
                self.assertIsNone(body["exposure_reduction_ratio"])
                self.assertIsNone(body["verified_exposure_reduction_ratio"])
                self.assertEqual(body["qualification"]["status"],"undefined_no_admitted_findings")
                self.assertFalse(report["effect_authorized"])
