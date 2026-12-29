"""Closed-span receipt is not a span-start timestamp or a protocol enum."""
import unittest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.closed_span_observations import (
    ClosedSpanObservation,
    TypedSpanOutcome,
    explicit_outcome,
    extract_closed_span_features,
)
from backend.evaluation.enriched_rca_features import extract_observed_trace_features


SCOPE = "a" * 64
EXPECTED = (SCOPE, 0., 100., 200.)


def observations(prefix, start, n, duration, outcome, *, receipt=None):
    return [
        ClosedSpanObservation(
            (f"{prefix}-{i}", "s", None, "svc", "operation",
             start + i / 1000, duration, outcome),
            start + i / 1000 + duration / 1e6 + .01 if receipt is None else receipt,
        )
        for i in range(n)
    ]


def extract(rows, **kwargs):
    return extract_closed_span_features(
        rows, case_token=SCOPE, reference_start_s=0., boundary_s=100., query_end_s=200., **kwargs
    )


def decide(trace, closed):
    out = rank_causal_case(
        candidates=["svc", "other"], series_by_column={}, trace_v2=trace,
        config=CausalEngineConfig(require_observed_trace_comparability=True, require_closed_span_receipts=closed),
        expected_closed_span_window=EXPECTED if closed else None,
    )
    return next(h["trace_score"] for h in out["hypotheses"] if h["service"] == "svc"), out["abstain"]


class ClosedTraceObservationTests(unittest.TestCase):
    def test_future_complete_spans_do_not_turn_unknown_reference_into_success(self):
        unknown = observations("a", 1., 10, 1000., TypedSpanOutcome("Unset"))
        crossing = observations("b", 99.9, 10, 2e6, TypedSpanOutcome("OK"))
        incident = observations("c", 110., 10, 1000., TypedSpanOutcome("ERROR"))
        rows = unknown + crossing + incident
        old = extract_observed_trace_features(
            [(*x.row[:7], x.row[7].otel_status) for x in rows], inject_time=100.
        )
        self.assertEqual(decide(old, False), (7.245, False))
        current = extract(rows)
        self.assertEqual(current["closed_span_receipt"]["incomplete_by_boundary"], 10)
        self.assertEqual(current["service_stats"]["svc"]["pre_known_statuses"], 0)
        self.assertEqual(decide(current, True), (0.0, True))

    def test_delayed_receipt_or_incomplete_query_span_is_not_available_evidence(self):
        pre = observations("pre", 1., 10, 1000., TypedSpanOutcome("OK"), receipt=120.)
        post = observations("post", 199.95, 10, 2e6, TypedSpanOutcome("ERROR"))
        result = extract(pre+post)
        self.assertEqual(result["closed_span_receipt"]["receipt_after_boundary"], 10)
        self.assertEqual(result["closed_span_receipt"]["incomplete_by_boundary"], 10)
        self.assertEqual(result["service_stats"], {})
        self.assertEqual(decide(result, True), (0.0, True))

    def test_typed_complete_observations_retain_genuine_change(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("OK", 200, "SERVER")) + observations(
            "post", 110., 10, 1000., TypedSpanOutcome("ERROR", 200, "SERVER")
        )
        result = extract(raw)
        self.assertEqual(result["closed_span_receipt"]["retained_receipt_known"], 20)
        self.assertEqual(decide(result, True), (8.4525, False))
        self.assertEqual(result["service_stats"]["svc"]["max_op_err_delta_lower_bound"], 1.)

    def test_opaque_protocol_status_never_substitutes_for_explicit_span_outcome(self):
        raw = observations("pre", 10., 10, 1000., 200) + observations("post", 110., 10, 1000., 404)
        old = extract_observed_trace_features([x.row for x in raw], inject_time=100.)
        self.assertEqual(decide(old, False), (8.4525, False))
        result = extract(raw)
        self.assertEqual(result["service_stats"]["svc"]["pre_known_statuses"], 0)
        self.assertEqual(result["service_stats"]["svc"]["post_known_statuses"], 0)
        self.assertEqual(decide(result, True), (0., True))
        self.assertIsNone(explicit_outcome(TypedSpanOutcome(None, 404, "CLIENT")))
        self.assertIsNone(explicit_outcome(TypedSpanOutcome("OK", 404, "CLIENT")))
        self.assertIsNone(explicit_outcome(TypedSpanOutcome("OK", 503, "SERVER")))
        self.assertIsNone(explicit_outcome(TypedSpanOutcome("OK", True)))
        self.assertEqual(explicit_outcome(TypedSpanOutcome("OK", 404, "SERVER")), "Ok")
        self.assertEqual(explicit_outcome(TypedSpanOutcome("ERROR", 200)), "Error")

    def test_event_time_only_and_unbound_legacy_are_not_as_of(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("OK")) + observations(
            "post", 110., 10, 1000., TypedSpanOutcome("ERROR"))
        unknown_receipt = [ClosedSpanObservation(x.row, None) for x in raw]
        current = extract(unknown_receipt)
        self.assertEqual(current["closed_span_receipt"]["receipt_unknown"], 20)
        self.assertEqual(decide(current, True), (0., True))
        retrospective = extract(unknown_receipt, require_receipt_clock=False)
        self.assertEqual(decide(retrospective, False), (8.4525, False))
        self.assertEqual(decide(retrospective, True), (0., True))
        legacy_aggregate = extract_observed_trace_features(
            [(*x.row[:7], x.row[7].otel_status) for x in raw], inject_time=100.)
        self.assertEqual(decide(legacy_aggregate, True), (0., True))

    def test_corruption_late_replays_and_budget_do_not_certify_clock_coverage(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("OK")) + observations(
            "post", 110., 10, 1000., TypedSpanOutcome("ERROR"))
        # A late replay of an already visible source event is not a new trial.
        raw += [ClosedSpanObservation(raw[0].row, 110.)]
        result = extract(raw)
        self.assertEqual(result["closed_span_receipt"]["receipt_after_boundary"], 1)
        self.assertEqual(result["closed_span_receipt"]["retained"], 20)
        self.assertEqual(decide(result, True), (8.4525, False))
        for patch in ({"retained_receipt_known": 19}, {"scanned": True}, {"retained_receipt_known": 21}):
            incompatible = {**result, "closed_span_receipt": {**result["closed_span_receipt"], **patch}}
            self.assertEqual(decide(incompatible, True), (0., True))
        bounded = extract(raw, max_rows=20)
        self.assertEqual(bounded["observation_counts"]["row_budget_reached"], 1)
        self.assertEqual(decide(bounded, True), (0., True))

    def test_rejected_trace_cannot_change_other_modality_decisions_or_confidence(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("OK")) + observations(
            "post", 110., 10, 1000., TypedSpanOutcome("ERROR"))
        good = extract(raw)
        bad = {**good, "status_code_coverage": 0.}
        args = dict(candidates=["svc", "other"],
                    series_by_column={"other_cpu": ([1.]*12, [2.]*12)},
                    config=CausalEngineConfig(require_observed_trace_comparability=True,
                                              require_closed_span_receipts=True),
                    expected_closed_span_window=EXPECTED)
        no_trace = rank_causal_case(**args)
        self.assertEqual(no_trace, rank_causal_case(**args, trace_v2=bad))
        # A sampled/truncated prefix may not contribute even quality credit.
        bounded = extract(raw, max_rows=20)
        self.assertEqual(no_trace, rank_causal_case(**args, trace_v2=bounded))

    def test_consistent_but_different_window_or_scope_is_not_the_expected_case(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("OK")) + observations(
            "post", 110., 10, 1000., TypedSpanOutcome("ERROR"))
        correct = extract(raw)
        wrong_scope = extract_closed_span_features(
            raw, case_token="b"*64, reference_start_s=0., boundary_s=100., query_end_s=200.)
        different_window = extract_closed_span_features(
            raw, case_token=SCOPE, reference_start_s=0., boundary_s=99., query_end_s=190.)
        self.assertEqual(decide(correct, True), (8.4525, False))
        self.assertEqual(decide(wrong_scope, True), (0., True))
        self.assertEqual(decide(different_window, True), (0., True))
        cfg = CausalEngineConfig(require_observed_trace_comparability=True, require_closed_span_receipts=True)
        args = dict(candidates=["svc", "other"], series_by_column={}, config=cfg)
        self.assertEqual(rank_causal_case(**args), rank_causal_case(**args, trace_v2=correct))
        with self.assertRaisesRegex(ValueError, "expected closed"):
            rank_causal_case(**args, expected_closed_span_window=(SCOPE, 100., 100., 200.))

    def test_same_closed_receipt_does_not_get_artificial_coverage_from_legacy_argument(self):
        raw = observations("pre", 10., 10, 1000., TypedSpanOutcome("Unset")) + observations(
            "post", 110., 10, 16000., TypedSpanOutcome("Unset"))
        trace = extract(raw)
        self.assertEqual(trace["status_code_coverage"], 0.)
        cfg = CausalEngineConfig(require_observed_trace_comparability=True, require_closed_span_receipts=True)
        args = dict(candidates=["svc", "other"], series_by_column={}, config=cfg, expected_closed_span_window=EXPECTED)
        self.assertEqual(rank_causal_case(**args, trace_summary=trace), rank_causal_case(**args, trace_v2=trace))

    def test_clock_validation_and_representational_boundary(self):
        called = []
        def untouched():
            called.append(True)
            yield None
        with self.assertRaisesRegex(ValueError, "clock"):
            extract(untouched(), max_rows=True)
        self.assertEqual(called, [])
        # At a large float epoch, an exactly boundary-complete span cannot be
        # certified as visible with the available clock resolution.
        anchor = 1700000000.
        span = ClosedSpanObservation(("trace", "s", None, "svc", "op", anchor+1, 1e6,
                                      TypedSpanOutcome("OK")), anchor+2.)
        result = extract_closed_span_features([span], case_token=SCOPE, reference_start_s=anchor,
                                               boundary_s=anchor+2., query_end_s=anchor+5.)
        self.assertEqual(result["closed_span_receipt"]["incomplete_by_boundary"], 1)
        with self.assertRaisesRegex(ValueError, "require observed"):
            rank_causal_case(candidates=[], series_by_column={},
                             config=CausalEngineConfig(require_closed_span_receipts=True))
