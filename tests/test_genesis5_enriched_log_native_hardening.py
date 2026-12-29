"""Native RCA extraction counterexamples; no benchmark answers or outside effects."""
from itertools import product
import random
import unittest
from unittest.mock import patch

from backend.evaluation.causal_rca_engine import rank_causal_case
from backend.evaluation.enriched_rca_features import (
    MAX_LOG_MESSAGE_CHARS,
    MAX_TEMPLATES_PER_SERVICE,
    _COMBINED_TOKEN_RE,
    _REMOTE_CLIENT_ERR_RE,
    _remote_client_error,
    _repl_token,
    extract_enriched_log_features,
    extract_enriched_trace_features,
    extract_observed_trace_features,
    normalize_log_template,
)


def rank(features):
    out = rank_causal_case(candidates=["svc", "quiet"], series_by_column={}, log_v2=features)
    return next(h["log_score"] for h in out["hypotheses"] if h["service"] == "svc"), out["abstain"]


class EnrichedLogNativeHardening(unittest.TestCase):
    def test_incomplete_prefix_cannot_invent_absent_incident(self):
        rows = [(float(i), "svc", "INFO heartbeat") for i in range(40)] + [
            (100.+i, "svc", "INFO heartbeat") for i in range(40)
        ]
        with self.assertRaisesRegex(ValueError, "row budget"):
            extract_enriched_log_features(rows, inject_time=100., max_rows=40)
        consumed = []
        def source():
            for row in rows:
                consumed.append(row)
                yield row
        with self.assertRaisesRegex(ValueError, "completeness"):
            extract_enriched_log_features(source(), inject_time=100., max_rows=40)
        self.assertEqual(len(consumed), 40)  # do not touch a 41st row
        # A full explicit collection can truthfully establish its input length.
        result = extract_enriched_log_features(rows, inject_time=100., max_rows=len(rows))
        self.assertFalse(result["svc"]["anomalous_traffic_drop"])
        self.assertEqual(rank(result), (0., True))

    def test_missing_complete_capture_phase_is_unknown_not_crash_or_novelty(self):
        normal = [(float(t), "svc", "INFO heartbeat") for t in range(40)]
        query = [(100.+t, "quiet", "INFO heartbeat") for t in range(40)]
        # Complete supplied sequence does not attest collection enrollment.
        for rows in (normal, normal+query):
            features = extract_enriched_log_features(rows, inject_time=100.)
            self.assertEqual(features["svc"]["post_logs"], 0)
            self.assertTrue(features["svc"]["query_log_observation_missing"])
            self.assertEqual(features["svc"]["log_drop_ratio"], 0.)
            self.assertFalse(features["svc"]["anomalous_traffic_drop"])
            self.assertEqual(rank(features), (0., True))
        post_only = [(100.+i, "svc", "ERROR NullPointerException") for i in range(50)]
        row = extract_enriched_log_features(post_only, inject_time=100.)["svc"]
        self.assertEqual(row["post_errors"], 50)
        self.assertTrue(row["reference_log_observation_missing"])
        self.assertEqual(row["err_surge_ratio"], 0.)
        self.assertEqual(row["novel_err_idf_score"], 0.)
        self.assertEqual(row["local_internal_err_delta"], 0)
        self.assertEqual(rank({"svc": row}), (0., True))

    def test_real_capacity_overflow_is_never_order_dependent_novelty(self):
        variants = [
            "ERROR variant " + " ".join(x)
            for x in product("abcdefghijklmnop", repeat=3)
        ]
        self.assertEqual(len(variants), MAX_TEMPLATES_PER_SERVICE)
        noise = [(i/100., "svc", t) for i, t in enumerate(variants)]
        recurring = [(i/100., "svc", "ERROR persistent retry budget") for i in range(200)]
        post = [(100.+t, s, text) for t, s, text in recurring + noise]
        a = extract_enriched_log_features(noise + recurring + post, inject_time=100.)
        b = extract_enriched_log_features(recurring + noise + post, inject_time=100.)
        self.assertEqual(a, b)
        row = a["svc"]
        self.assertEqual(row["pre_errors"], 4296)
        self.assertEqual(row["post_errors"], 4296)
        self.assertEqual(row["err_surge_ratio"], 1.)
        self.assertTrue(row["error_template_evidence_incomplete"])
        self.assertTrue(row["behavior_template_evidence_incomplete"])
        self.assertEqual(row["novel_err_unique_count"], 0)
        self.assertEqual(rank(a), (0., True))

    def test_clipped_peer_cannot_certify_unique_template_in_complete_service(self):
        common = "ERROR persistent retry"
        rows = [(float(i), "svc", "INFO heartbeat") for i in range(30)]
        rows += [(100.+i, "svc", common) for i in range(30)]
        rows += [(float(i), "quiet", "ERROR distinct " + label)
                 for i, label in enumerate(("alpha", "beta", "gamma", "delta"))]
        rows += [(100.+i, "quiet", "ERROR distinct " + label)
                 for i, label in enumerate(("alpha", "beta", "gamma", "delta"))]
        with patch("backend.evaluation.enriched_rca_features.MAX_TEMPLATES_PER_SERVICE", 3):
            observed = extract_enriched_log_features(rows, inject_time=100.)
        full = extract_enriched_log_features(rows, inject_time=100.)
        self.assertEqual(full["svc"]["novel_err_unique_count"], 1)
        self.assertFalse(observed["svc"]["error_template_evidence_incomplete"])
        self.assertTrue(observed["quiet"]["error_template_evidence_incomplete"])
        self.assertEqual(observed["svc"]["unknown_error_template_peers"], 1)
        self.assertEqual(observed["svc"]["novel_err_unique_count"], 0)
        self.assertAlmostEqual(observed["svc"]["novel_err_idf_score"],
                               full["svc"]["novel_err_idf_score"]/4, places=3)
        # Actual complete local logs remain present; only unsupported unique
        # attribution is weakened, not the positive symptom observations.
        self.assertEqual(observed["svc"]["post_errors"], 30)

    def test_named_fully_unobserved_peer_is_not_proof_of_template_uniqueness(self):
        rows = [(float(i), "svc", "INFO heartbeat") for i in range(50)] + [
            (100.+i, "svc", "ERROR operation failed") for i in range(50)]
        known_observed = extract_enriched_log_features(rows, inject_time=100., candidate_services={"svc"})
        absent_peer = extract_enriched_log_features(rows, inject_time=100., candidate_services={"svc", "quiet"})
        self.assertEqual(known_observed["svc"]["novel_err_unique_count"], 1)
        self.assertEqual(absent_peer["svc"]["novel_err_unique_count"], 0)
        self.assertAlmostEqual(absent_peer["svc"]["novel_err_idf_score"],
                               known_observed["svc"]["novel_err_idf_score"]/4, places=3)
        self.assertEqual(absent_peer["svc"]["unknown_error_template_peers"], 1)
        self.assertEqual(set(absent_peer), {"svc"})  # no fictitious quiet records
        self.assertEqual(known_observed, extract_enriched_log_features(rows, inject_time=100.))

    def test_error_onset_never_borrowed_from_benign_first_line(self):
        pre = [(float(t), "svc", "heartbeat ready") for t in range(50)]
        same_first_line = [(101., "svc", "request accepted")] + [
            (110.+t, "svc", "request accepted\nERROR operation failed") for t in range(5)
        ]
        row = extract_enriched_log_features(pre+same_first_line, inject_time=100.)["svc"]
        self.assertEqual(row["novel_err_unique_count"], 1)
        self.assertEqual(row["post_errors"], 5)
        self.assertEqual(row["first_novel_err_onset_s"], 10.0)
        # A known matched error surge must use the same error-only clock.
        prior_error = [(1., "svc", "request accepted\nERROR operation failed")]
        row = extract_enriched_log_features(pre+prior_error+same_first_line, inject_time=100.)["svc"]
        self.assertGreater(row["err_template_surge_idf_score"], 0.)
        self.assertEqual(row["first_novel_err_onset_s"], 10.0)

    def test_missing_bodies_never_become_novel_behavior_or_known_normal_errors(self):
        pre = [(i/100., "svc", "INFO heartbeat") for i in range(10000)]
        post = [(200.+i/100., "svc", None) for i in range(10000)]
        features = extract_enriched_log_features(pre+post, inject_time=200.)
        self.assertEqual(features["svc"]["post_logs"], 10000)
        self.assertTrue(features["svc"]["log_content_incomplete"])
        self.assertEqual(features["svc"]["novel_behav_idf_score"], 0.)
        self.assertEqual(rank(features), (0., True))
        unknown = [(float(i), "svc", "  ") for i in range(40)]
        actual = [(200.+i, "svc", "ERROR known failures") for i in range(40)]
        row = extract_enriched_log_features(unknown + actual, inject_time=200.)["svc"]
        self.assertEqual(row["post_errors"], 40)
        self.assertEqual(row["err_surge_ratio"], 0.)
        self.assertEqual(row["novel_err_idf_score"], 0.)
        for message in ("ERROR connection refused", "ERROR NullPointerException"):
            observed = [(200.+i, "svc", message) for i in range(40)]
            row = extract_enriched_log_features(unknown + observed, inject_time=200.)["svc"]
            self.assertEqual(row["post_errors"], 40)
            self.assertEqual(row["remote_client_err_delta"], 0)
            self.assertEqual(row["local_internal_err_delta"], 0)

    def test_parser_equivalence_on_valid_and_mixed_malformed_text(self):
        rng = random.Random(417)
        parts = ["[[[[", "[][]]]", "['quoted text']", "'abc [def]", "abc'",
                 "2026-12-29T15:45:32Z", "1.2.3.4", "foo=abc-value", '"q"',
                 "upstream", "\n", "\t", "error", "timeout", "failed", "panic", "status=502",
                 "[", "]", "   ", "foo"]
        for _ in range(2000):
            raw = "".join(rng.choices(parts, k=rng.randrange(0, 50)))
            first = raw.strip().split("\n", 1)[0]
            self.assertEqual(normalize_log_template(raw), _COMBINED_TOKEN_RE.sub(_repl_token, first)[:160])
            self.assertEqual(_remote_client_error(raw), bool(_REMOTE_CLIENT_ERR_RE.search(raw)))
        self.assertEqual(normalize_log_template("["*8000), "["*160)
        self.assertFalse(_remote_client_error("upstream "*800+"panic"))

    def test_incomplete_span_prefix_cannot_synthesize_missing_post_and_native_root(self):
        spans = [(f"{p}-{i}", "span", None, "svc", "op", 100.*p+i, 1000., "OK")
                 for p in (0, 1) for i in range(30)]
        clipped = extract_observed_trace_features(spans, inject_time=100., max_rows=30)
        self.assertEqual(clipped["observation_counts"]["rows_read"], 30)
        self.assertEqual(clipped["observation_counts"]["row_budget_reached"], 1)
        self.assertEqual(clipped["comparison_unavailable_reason"], "row_budget_reached")
        self.assertEqual(clipped["service_stats"], {})
        self.assertEqual(clipped["edges_v2"], [])
        full = extract_observed_trace_features(spans, inject_time=100., max_rows=100)
        for trace in (clipped, full):
            output = rank_causal_case(candidates=["svc", "quiet"], series_by_column={}, trace_v2=trace)
            self.assertTrue(output["abstain"])
            self.assertEqual(output["hypotheses"][0]["trace_score"], 0.)
        # Historical complete input remains replayable; incomplete prefix fails
        # closed before it can be interpreted as actual absence of post spans.
        with self.assertRaisesRegex(ValueError, "row budget"):
            extract_enriched_trace_features(spans, inject_time=100., max_rows=30)
        self.assertEqual(extract_enriched_trace_features(spans, inject_time=100.,
                                                         max_rows=60)["total_spans_processed"], 60)
        pulled = []
        def source():
            for row in spans:
                pulled.append(row)
                yield row
        with self.assertRaisesRegex(ValueError, "completeness"):
            extract_enriched_trace_features(source(), inject_time=100., max_rows=30)
        self.assertEqual(len(pulled), 30)
        with self.assertRaisesRegex(ValueError, "boundary"):
            extract_enriched_trace_features([], inject_time=float("nan"))

    def test_invalid_source_contract_cannot_coerce_or_scan_untrusted_objects(self):
        invalid = [(), (1., "svc"), (True, "svc", "INFO"), (float("nan"), "svc", "INFO"),
                   (10**500, "svc", "INFO"), (1., " svc", "INFO"), (1., "svc", object())]
        for row in invalid:
            with self.subTest(row=str(type(row))):
                with self.assertRaisesRegex(ValueError, "invalid"):
                    extract_enriched_log_features([row], inject_time=100.)
        with self.assertRaisesRegex(ValueError, "oversized"):
            normalize_log_template("a"*(MAX_LOG_MESSAGE_CHARS+1))
        with self.assertRaisesRegex(ValueError, "row budget"):
            extract_enriched_log_features([], inject_time=100., max_rows=True)
        with self.assertRaisesRegex(ValueError, "boundary"):
            extract_enriched_log_features([], inject_time=float("inf"))
        with patch("backend.evaluation.enriched_rca_features.MAX_LOG_TEXT_CHARS", 10):
            with self.assertRaisesRegex(ValueError, "text budget"):
                extract_enriched_log_features([(1., "svc", "abcdef"), (2., "svc", "ghijkl")], inject_time=100.)
        with patch("backend.evaluation.enriched_rca_features.MAX_LOG_SERVICES", 1):
            with self.assertRaisesRegex(ValueError, "service budget"):
                extract_enriched_log_features([(1., "svc", "a"), (2., "quiet", "b")], inject_time=100.)
