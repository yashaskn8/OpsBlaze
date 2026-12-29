"""Reproduced source-level log symptom mistakes on exact controlled observations."""
from dataclasses import replace
from hashlib import sha256
import unittest

from backend.evaluation.causal_rca_engine import rank_causal_case
from backend.evaluation.enriched_rca_features import extract_enriched_log_features
from backend.evaluation.observed_log_contrasts import (
    LogWindow,
    ProjectedLog,
    TypedLogSeverity,
    explicit_error,
    project_logs,
    rank_observed_log_case,
)


SCOPE = "a" * 64
WINDOW = LogWindow(SCOPE, 0., 60., 120., 10)
ROSTER = ("svc", "quiet")


def token(message):
    return sha256(message.encode()).hexdigest()


def project(rows, *, require=True, cap=500_000):
    # Legacy gets the exact identical recorded timestamp, service and message;
    # new code sees only opaque template token and source-declared severity.
    masked = [
        ProjectedLog(SCOPE, entity, token(msg), time, receipt, sev)
        for time, entity, msg, sev, receipt in rows
    ]
    return project_logs(masked, WINDOW, require_receipt_clock=require, max_rows=cap)


def decide(panel, **kwargs):
    return rank_observed_log_case(ROSTER, panel, expected=WINDOW, **kwargs)


def legacy(rows):
    values = [(t, s, msg) for t, s, msg, _, _ in rows]
    result = rank_causal_case(candidates=list(ROSTER), series_by_column={},
                              log_v2=extract_enriched_log_features(values, inject_time=60.))
    return next(r["log_score"] for r in result["hypotheses"] if r["service"] == "svc"), result["abstain"]


def captures(message, severity, phase, count=100):
    return [(phase*60.+j*.5, "svc", message, severity, phase*60.+j*.5+.01)
            for j in range(count)]


class ObservedLogComparisons(unittest.TestCase):
    def test_benign_info_keywords_dont_become_errors_or_root(self):
        rows = captures("INFO heartbeat healthy", TypedLogSeverity(text_level="INFO"), 0) + captures(
            "INFO error budget remains healthy", TypedLogSeverity(text_level="INFO"), 1)
        self.assertEqual(legacy(rows), (6.1116, False))
        out = decide(project(rows))
        self.assertEqual(out["methods"]["matched_template"]["selected"], [])
        self.assertEqual(out["methods"]["typed_lines"]["selected"], [])
        self.assertTrue(out["unavailable"])  # the changed templates were unpaired

    def test_absence_of_query_capture_not_crash_or_known_healthy(self):
        rows = captures("INFO heartbeat healthy", TypedLogSeverity(text_level="INFO"), 0)
        # The pre-hardening native extractor gave (8.5, False), a false
        # crash/root claim for absent query capture. That historical result
        # remains in the exact previous revision and qualification receipt.
        # The current native baseline must also abstain, not fabricate a
        # measured traffic collapse; retain its actual supplied raw counts.
        self.assertEqual(legacy(rows), (0.0, True))
        features = extract_enriched_log_features(
            [(t, entity, msg) for t, entity, msg, _, _ in rows], inject_time=60.,
        )["svc"]
        self.assertEqual(features["pre_logs"], len(rows))
        self.assertEqual(features["post_logs"], 0)
        self.assertTrue(features["query_log_observation_missing"])
        self.assertEqual(features["log_drop_ratio"], 0.0)
        self.assertFalse(features["anomalous_traffic_drop"])
        out = decide(project(rows))
        self.assertEqual(out["support"], {})
        self.assertTrue(out["receipt_valid"])
        self.assertTrue(out["unavailable"])
        self.assertTrue(all(not row["selected"] for row in out["methods"].values()))

    def test_real_typed_error_without_error_keyword_stays_visible(self):
        rows = captures("retry budget reached", TypedLogSeverity(9, "INFO"), 0) + captures(
            "retry budget reached", TypedLogSeverity(17, "ERROR"), 1)
        self.assertEqual(legacy(rows), (0., True))
        panel = project(rows)
        out = decide(panel)
        self.assertEqual(out["methods"]["matched_template"]["selected"], ["svc"])
        self.assertAlmostEqual(out["methods"]["matched_template"]["strength"], 5/6)
        self.assertEqual(out["support"]["svc"], dict(reference_blocks=5, query_blocks=5, matched_templates=1))

    def test_stable_information_error_mix_and_replayed_lines(self):
        rows = []
        for phase in (0, 1):
            for block in range(6):
                at = phase*60. + block*10. + 1.
                for message, sev, n in (
                    ("routine report", TypedLogSeverity(9), 99 if phase == 0 else 1),
                    ("retry exhausted", TypedLogSeverity(17), 1 if phase == 0 else 99)
                ):
                    rows += [(at, "svc", message, sev, at+.01)]*n
        out = decide(project(rows))
        self.assertEqual(out["methods"]["typed_lines"]["selected"], ["svc"])
        self.assertGreater(out["methods"]["typed_lines"]["strength"], .9)
        self.assertEqual(out["methods"]["matched_template"]["selected"], [])
        self.assertEqual(out["methods"]["pooled_templates"]["selected"], [])
        # Replaying every row across a block changes raw counts only; the
        # deduped template opportunities and ranking are invariant.
        replay = decide(project(rows*2))
        self.assertEqual(out["methods"]["matched_template"], replay["methods"]["matched_template"])
        self.assertEqual(out["methods"]["pooled_templates"], replay["methods"]["pooled_templates"])

    def test_unknown_normal_and_missing_query_blocks_stay_unknown(self):
        rows = captures("retry reached", TypedLogSeverity(), 0) + captures(
            "retry reached", TypedLogSeverity(text_level="ERROR"), 1)
        self.assertEqual(decide(project(rows))["methods"]["matched_template"]["selected"], [])
        # Hundreds of duplicate errors in one query block are one observed
        # opportunity and cannot satisfy matched window support.
        rows = captures("retry reached", TypedLogSeverity(text_level="INFO"), 0) + [
            (61., "svc", "retry reached", TypedLogSeverity(text_level="ERROR"), 61.01)]*500
        self.assertEqual(decide(project(rows))["methods"]["matched_template"]["selected"], [])
        self.assertIsNone(explicit_error(TypedLogSeverity(9, "ERROR")))
        self.assertIsNone(explicit_error(TypedLogSeverity(True, "ERROR")))
        self.assertIsNone(explicit_error("ERROR"))
        self.assertIsNone(explicit_error(TypedLogSeverity(25, "INFO")))
        self.assertTrue(explicit_error(TypedLogSeverity(17, "ERROR")))

    def test_receipt_scope_window_truncation_and_late_receipts(self):
        normal = captures("retry reached", TypedLogSeverity(9), 0)
        incident = captures("retry reached", TypedLogSeverity(17), 1)
        rows = normal+incident
        valid = project(rows)
        delayed = [(t, s, msg, sev, 70.) for t,s,msg,sev,_ in normal] + incident
        self.assertEqual(project(delayed).late, len(normal))
        self.assertEqual(decide(project(delayed))["methods"]["matched_template"]["selected"], [])
        retrospective = project([(t,s,msg,sev,None) for t,s,msg,sev,_ in rows], require=False)
        self.assertTrue(decide(retrospective)["unavailable"])
        self.assertEqual(decide(retrospective, allow_event_time_only=True)["methods"]["matched_template"]["selected"], ["svc"])
        self.assertTrue(rank_observed_log_case(ROSTER, valid, expected=replace(WINDOW, case_token="b"*64))["unavailable"])
        self.assertTrue(rank_observed_log_case(ROSTER, valid, expected=replace(WINDOW, query_end_s=130.))["unavailable"])
        self.assertTrue(decide(project(rows, cap=len(rows)))["unavailable"])
        self.assertTrue(decide(replace(valid, admitted=valid.admitted+1))["unavailable"])
        self.assertTrue(decide(replace(valid, blocks=valid.blocks + valid.blocks[:1]))["unavailable"])
        foreign = ProjectedLog("b"*64, "svc", token("other"), 1., 1.01, TypedLogSeverity(17))
        self.assertTrue(decide(project_logs([foreign], WINDOW))["unavailable"])

    def test_repeated_logs_with_two_equal_candidates_preserve_alternatives(self):
        rows = captures("retry reached", TypedLogSeverity(9), 0) + captures(
            "retry reached", TypedLogSeverity(17), 1)
        rows += [(t,"quiet",msg,sev,r) for t,_,msg,sev,r in rows]
        result = decide(project(rows))["methods"]["matched_template"]
        self.assertEqual(result["selected"], ["quiet", "svc"])
        self.assertEqual(result["tied_top"], 2)

    def test_duplicate_template_dimensions_cannot_magnify_matched_maximum(self):
        rows = captures("retry reached", TypedLogSeverity(9), 0) + captures(
            "retry reached", TypedLogSeverity(17), 1)
        one = decide(project(rows))["methods"]["matched_template"]
        clones = rows + [(t,svc,msg+" independent clone",sev,r) for t,svc,msg,sev,r in rows]
        many = decide(project(clones))["methods"]["matched_template"]
        self.assertEqual(one, many)
        with self.assertRaisesRegex(ValueError, "collection"):
            rank_observed_log_case("svc", project(rows), expected=WINDOW)

    def test_invalid_block_design_rejected_without_consuming_data(self):
        with self.assertRaisesRegex(ValueError, "full"):
            LogWindow(SCOPE, 0., 61., 120., 10)
        called = []
        def rows():
            called.append(True)
            yield None
        with self.assertRaises(ValueError):
            project_logs(rows(), WINDOW, max_rows=True)
        self.assertEqual(called, [])
