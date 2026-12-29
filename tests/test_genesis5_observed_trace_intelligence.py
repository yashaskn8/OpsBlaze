"""Source-level falsification: historical and opt-in RCA on identical measured rows."""
import unittest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.enriched_rca_features import extract_enriched_trace_features, extract_observed_trace_features


def rows(records, phase=0, entity="target"):
    return [
        (f"{entity}-{phase}-{i}", "s", None, entity, operation, phase * 100. + i / 20., duration, status)
        for i, (operation, duration, status) in enumerate(records)
    ]


def evaluate(record, strict=False, config=None, **options):
    return rank_causal_case(candidates=["target", "quiet"], series_by_column={}, trace_v2=record,
                            config=config or CausalEngineConfig(require_observed_trace_comparability=strict),
                            **options)


def score(result, entity="target"):
    return next(x["trace_score"] for x in result["hypotheses"] if x["service"] == entity)


class MatchedObservedTraceIntelligence(unittest.TestCase):
    def test_all_unknown_normal_status_is_not_a_measured_increase(self):
        observed = extract_observed_trace_features(
            rows([("same", 1000., None)] * 20) + rows([("same", 1000., 500)] * 20, 1),
            inject_time=100.)
        self.assertEqual(observed["service_stats"]["target"]["max_op_err_delta_lower_bound"], 0.)
        old, strict = evaluate(observed), evaluate(observed, True)
        self.assertGreater(score(old), 5.5)
        self.assertFalse(old["abstain"])
        self.assertEqual(score(strict), 0.)
        self.assertTrue(strict["abstain"])

    def test_no_post_spans_does_not_establish_a_crash(self):
        observed = extract_observed_trace_features(rows([("same", 1000., 200)] * 25), inject_time=100.)
        self.assertFalse(evaluate(observed)["abstain"])
        self.assertEqual(score(evaluate(observed, True)), 0.)
        self.assertTrue(evaluate(observed, True)["abstain"])

    def test_mixture_reversal_is_not_a_local_latency_change(self):
        # Both operations are invariant; only the request mix changed.
        fast, slow = ("fast", 1000., 200), ("slow", 16000., 200)
        observed = extract_observed_trace_features(
            rows([fast] * 95 + [slow] * 5) + rows([fast] * 5 + [slow] * 95, 1), inject_time=100.)
        self.assertGreater(score(evaluate(observed)), 5.5)
        self.assertEqual(observed["service_stats"]["target"]["max_matched_op_duration_ratio"], 1.)
        strict = evaluate(observed, True)
        self.assertEqual(score(strict), 0.)
        self.assertTrue(strict["abstain"])

    def test_true_operation_change_retains_positive_signal_despite_pool_mix(self):
        fast = ("fast", 1000., 200)
        observed = extract_observed_trace_features(
            rows([fast] * 95 + [("slow", 16000., 200)] * 10)
            + rows([fast] * 95 + [("slow", 160000., 200)] * 10, 1), inject_time=100.)
        strict = evaluate(observed, True)
        self.assertGreater(score(strict), 0.)
        self.assertTrue(any("inclusive_latency(10.0x)" in reason for reason in strict["hypotheses"][0]["supporting_observations"]))
        evidence = extract_enriched_trace_features(
            rows([fast] * 95) + rows([fast] * 95, 1), inject_time=100.)
        self.assertNotIn("max_matched_op_duration_ratio", evidence["service_stats"]["target"])
        self.assertEqual(score(evaluate(evidence, True)), 0.)

    def test_partial_reference_has_identified_positive_lower_bound_and_both_errors_survive(self):
        observed = extract_observed_trace_features(
            rows([("same", 1000., None)] * 10 + [("same", 1000., 200)] * 10)
            + rows([("same", 1000., 500)] * 20, 1), inject_time=100.)
        self.assertEqual(observed["service_stats"]["target"]["max_op_err_delta_lower_bound"], .5)
        strict = evaluate(observed, True)
        self.assertGreater(score(strict), 5.5)
        self.assertFalse(strict["abstain"])
        self.assertTrue(any("observed_error_lower_bound(0.50)" in reason for reason in strict["hypotheses"][0]["supporting_observations"]))

    def test_bad_or_unbounded_aggregate_never_becomes_positive_evidence(self):
        raw = rows([("a", 1000., 200)] * 20) + rows([("a", 16000., 500)] * 20, 1)
        observed = extract_observed_trace_features(raw, inject_time=100.)
        row = observed["service_stats"]["target"]
        for key, value in (("matched_op_status_bounds", 21), ("max_op_err_delta_lower_bound", True),
                           ("max_op_err_delta_lower_bound", 5.0), ("matched_op_duration_comparisons", 17),
                           ("max_matched_op_duration_ratio", float("nan"))):
            probe = {**row, key: value}
            if key in ("matched_op_status_bounds", "max_op_err_delta_lower_bound"):
                probe["matched_op_duration_comparisons"] = 0
            else:
                probe["matched_op_status_bounds"] = 0
            changed = {**observed, "service_stats": {"target": probe}}
            self.assertEqual(score(evaluate(changed, True)), 0.)
        bounded = extract_observed_trace_features(raw, max_rows=25, inject_time=100.)
        self.assertEqual(bounded["observation_counts"]["row_budget_reached"], 1)
        self.assertEqual(score(evaluate(bounded, True)), 0.)

    def test_unqualified_topology_cannot_synthesize_a_positive_observed_trace_hypothesis(self):
        observed = extract_observed_trace_features(
            rows([("a", 1000., None)] * 20) + rows([("a", 1000., 500)] * 20, 1), inject_time=100.)
        base = evaluate(observed, True)
        graph = {**observed, "edges": [["target", "quiet"]]}
        self.assertEqual(base, evaluate(graph, True))
        self.assertTrue(base["abstain"])
        self.assertTrue(any("trace_graph_not_qualified" in x for x in base["hypotheses"][0]["confidence_limitations"]))

    def test_legacy_factories_do_not_enable_or_reuse_new_calibration(self):
        for factory in (CausalEngineConfig, CausalEngineConfig.omega_x_v3, CausalEngineConfig.omega_xi_v4,
                        CausalEngineConfig.omega_xii_v5, CausalEngineConfig.omega_xiii_v6):
            self.assertFalse(factory().require_observed_trace_comparability)
        with self.assertRaisesRegex(ValueError, "separately qualified"):
            evaluate({}, config=CausalEngineConfig(require_observed_trace_comparability=True, cal_slope=1.))
