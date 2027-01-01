from dataclasses import replace

import pytest

from backend.investigator.multimodal_rca import (
    SpanSample,
    merge_span_summaries,
    score_trace_decomposition,
    summarize_spans,
)


def _span(i, duration=10):
    return SpanSample(str(i), "p", "root", "svc", "task", 1_000, 1_000 + duration * 1000, duration)


def test_duplicates_conflicts_cycles_and_missing_are_not_measurements():
    a = _span(1)
    assert summarize_spans([a, a])["svc"]["svc"]["count"] == 1
    assert not summarize_spans([a, replace(a, operation="different")])["svc"]
    assert not summarize_spans([replace(a, parent_id="c"), replace(a, span_id="c", parent_id="p")])["svc"]
    for invalid in (-1, float("nan"), float("inf")):
        assert not summarize_spans([replace(a, duration_us=invalid)])["svc"]
    assert not summarize_spans([replace(a, end_ns=1)])["svc"]
    assert summarize_spans([_span(0, 0)])["svc"]["svc"]["self_mean"] == 0
    assert summarize_spans([replace(a, parent_id="unknown")])["meta"]["orphan_parents"] == 1


def test_window_quantile_count_and_order_invariance():
    small = [_span(i) for i in range(100)]
    tail = [_span(101, 1_000)]
    pooled = merge_span_summaries([summarize_spans(small), summarize_spans(tail)])
    assert pooled["svc"]["svc"]["tot_p90"] == 10
    assert pooled["svc"]["svc"]["tot_mean"] == pytest.approx(2000 / 101)
    spans = [_span(i, i) for i in range(500)]
    for limit in (50, 500):
        x, y = [
            summarize_spans(src, max_spans=limit, max_samples_per_key=16) for src in (spans, reversed(spans))
        ]
        assert x == y
        assert x["meta"]["dropped_overflow"] == 500 - limit
        assert x["svc"]["svc"]["tot_n"] == limit
        if limit == 500:
            assert x["svc"]["svc"]["tot_mean"] == 249.5
            assert (
                x["svc"]["svc"]["tot_p90"]
                == merge_span_summaries(
                    [summarize_spans(part, max_samples_per_key=16) for part in (spans[:175], spans[175:])]
                )["svc"]["svc"]["tot_p90"]
            )


def test_clock_domains_and_identical_processing_or_transport_delay():
    def window(extra):
        parents = [_span(i, 1000 + extra) for i in range(4)]
        children = [
            replace(
                _span(i, 800),
                service="remote",
                span_id="c",
                parent_id="p",
                start_ns=9_000_000,
                end_ns=9_800_000,
            )
            for i in range(4)
        ]
        return summarize_spans(parents + children, max_samples_per_key=2)

    b, d = window(0), window(20_000)
    assert d["svc"]["svc"]["self_n"] == 0
    assert d["edges"]["svc->remote"]["rtt_pairs"] == 4
    assert d["edges"]["svc->remote"]["req_n"] == 0
    result = score_trace_decomposition(b, d)
    assert result["edge_hypotheses"][0]["mechanism_ambiguous"]
    assert result["causal_certifications"] == []
    a = replace(_span(1), clock_id="process")
    kids = [
        replace(a, span_id=str(i), parent_id="p", duration_us=5, start_ns=t, end_ns=t + 5000)
        for i, t in enumerate((1000, 3000))
    ]
    same = summarize_spans([a, *kids])
    assert same["svc"]["svc"]["self_mean"] == pytest.approx((3 + 5 + 5) / 3)
    assert summarize_spans([a, replace(kids[0], end_ns=15000)])["svc"]["svc"]["self_n"] == 1
    for child in (replace(kids[0], asynchronous=True), replace(kids[0], clock_id="other")):
        assert summarize_spans([a, child])["meta"]["self_unavailable"] == 1


def test_mixed_legacy_tail_remains_unknown_and_pair_kind_is_checked():
    a = replace(_span(1), kind="client", clock_id="shared")
    child = replace(a, kind="server", parent_id="p", span_id="s", service="other")
    current = summarize_spans([a, child])
    edge = current["edges"]["svc->other"]
    assert edge["rpc_pairs"] == edge["req_n"] == 1
    assert edge["rtt_mean"] == 0
    bad = summarize_spans([a, replace(child, kind="client")])
    assert bad["edges"]["svc->other"]["rtt_mean"] is None
    old = {"svc": {"svc": {"count": 10, "tot_mean": 9, "tot_p90": 17}}}
    mix = merge_span_summaries([current, old])
    assert merge_span_summaries([mix, current])["svc"]["svc"]["tot_p90"] is None
