"""Source-level probability display controls, not a calibration dataset."""
from dataclasses import asdict
from datetime import UTC, datetime
import json
import unittest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def records():
    return [build_evidence_record(
        source_kind="service_health", source_id=f"fixture-{name}", target_service=name,
        observed_at=NOW, payload={"status_code": 503, "healthy": False},
    ) for name in ("one", "two")]


class RuntimeCalibrationContract(unittest.TestCase):
    def test_invalid_probability_never_becomes_calibrated_value(self):
        evidence = records()
        incumbent = analyze_operational_evidence(evidence, now=NOW)
        for value in (float("nan"), float("inf"), -float("inf"), 1.5, -.1, True, "0.7", 10**1000, None):
            with self.subTest(kind=type(value).__name__):
                out = analyze_operational_evidence(evidence, now=NOW, calibrator=lambda _, v=value: v)
                assert out.root_causes == incumbent.root_causes
                assert out.hypotheses == incumbent.hypotheses
                assert out.recommendations == incumbent.recommendations
                assert out.decision == incumbent.decision
                assert out.score_kind == incumbent.score_kind
                assert out.is_calibrated_probability is False
                assert out.evidence_summary["calibration_status"] == "INVALID_CALIBRATOR_OUTPUT"
                json.dumps(asdict(out), allow_nan=False)

    def test_one_bad_result_invalidates_the_whole_report_display(self):
        vals = iter([0.9, float("nan")])
        evidence = records()
        out = analyze_operational_evidence(evidence, now=NOW, calibrator=lambda _: next(vals))
        assert not out.is_calibrated_probability
        assert all(h.calibrated_probability is None and not h.is_calibrated_probability
                   for h in out.hypotheses)
        assert all(r["calibrated_probability"] is None for r in out.root_causes)
        assert all(r.auto_execute is False for r in out.recommendations)
        json.dumps(asdict(out), allow_nan=False)

    def test_probability_scope_and_empty_report(self):
        evidence = records()
        out = analyze_operational_evidence(evidence, now=NOW, calibrator=lambda _: .7)
        assert out.is_calibrated_probability
        assert all(r["calibrated_probability"] == .7 for r in out.root_causes)
        assert out.evidence_summary["calibration_scope"] == "per_hypothesis_not_complete_root_set"
        empty = analyze_operational_evidence([], now=NOW, calibrator=lambda _: .9)
        assert empty.decision == "ABSTAIN" and not empty.is_calibrated_probability
        assert empty.evidence_summary["calibration_status"] == "NO_CALIBRATABLE_HYPOTHESES"
        untouched = analyze_operational_evidence(evidence, now=NOW)
        assert "calibration_scope" not in untouched.evidence_summary

    def test_numeric_calibrator_exception_remains_ordinal(self):
        def bad(_):
            raise OverflowError("fixture")
        evidence = records()
        out = analyze_operational_evidence(evidence, now=NOW, calibrator=bad)
        assert out.hypotheses == analyze_operational_evidence(evidence, now=NOW).hypotheses
        assert out.evidence_summary["calibration_status"] == "INVALID_CALIBRATOR_OUTPUT"
