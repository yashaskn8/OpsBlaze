"""Missingness and clock evidence must not be transformed into freshness."""
import json
import unittest
from dataclasses import asdict
from decimal import Decimal

from backend.telemetry_intelligence import classify_observation_state


def classify(**updates):
    args = {"source_id": "s", "entity_id": "e", "raw_value": "1.25",
                "source_enrolled_and_reporting": True, "observed_ts": 101, "expected_ts": 100}
    return classify_observation_state(**(args | updates))


class TestObservationClock(unittest.TestCase):
    def test_ambiguous_values_are_not_measurements(self):
        for value in (True, False, 10**1000, b"2", [], float("inf")):
            with self.subTest(kind=type(value)):
                self.assertEqual(classify(raw_value=value).state, "INVALID_OBSERVATION")

    def test_missing_malformed_or_overflowing_clocks_never_assert_freshness(self):
        for times in [(None, None), (None, 1), (True, 1), ("7", 1),
                      (float("nan"), 1), (1, float("inf")), (1e308, -1e308)]:
            with self.subTest(times=times):
                item = classify(observed_ts=times[0], expected_ts=times[1])
                self.assertEqual(item.state, "INVALID_OBSERVATION")
                self.assertIsNone(item.delay_seconds)
                json.dumps(asdict(item), allow_nan=False)

    def test_configuration_and_source_flags_are_typed(self):
        for limit in (None, -1, float("nan"), float("inf"), True, 10**1000):
            with self.assertRaises(ValueError):
                classify(max_delay_seconds=limit)
        with self.assertRaises(TypeError):
            classify(source_enrolled_and_reporting="false")

    def test_valid_bound_and_absence_precedence(self):
        self.assertEqual(classify(max_delay_seconds=1).state, "HEALTHY_OBSERVED")
        self.assertEqual(classify(raw_value=0, max_delay_seconds=0).state, "DELAYED_OBSERVATION")
        self.assertEqual(classify(raw_value="0.0", observed_ts=99).delay_seconds, 0)
        self.assertEqual(classify(raw_value=None, observed_ts=None).state, "MISSING_OBSERVATION")
        item = classify(source_enrolled_and_reporting=False, observed_ts=float("nan"))
        self.assertEqual(item.state, "MISSING_SOURCE")
        json.dumps(asdict(item), allow_nan=False)

    def test_decimal_database_values_retain_finite_numeric_classification(self):
        item = classify(raw_value=Decimal("1.25"))
        self.assertEqual((item.state, item.value), ("HEALTHY_OBSERVED", 1.25))
        self.assertEqual(classify(raw_value=Decimal("-0")).state, "OBSERVED_ZERO")
        for value in (Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("1e1000000"),
                      True, "not a decimal"):
            with self.subTest(kind=type(value), value=str(value)):
                self.assertEqual(classify(raw_value=value).state, "INVALID_OBSERVATION")
