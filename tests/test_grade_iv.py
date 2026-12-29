import numpy as np
import pytest

from scripts import genesis3_sparse_grade as design
from scripts import grade_iv_causal as causal
from scripts import grade_iv_stack as stack


def test_orientation_truth_and_counterfactual_are_grader_only():
    cases = dict(design.cases("orientation", np.random.default_rng(71)))
    _, _, original, graphs, _ = cases["null"]
    _, _, observed, _, roots = cases["cancellation"]
    nodes, edges = causal.propagation(original, observed, graphs, roots)
    assert nodes and not nodes.intersection(roots)
    assert all(child in nodes for _, child in edges)
    assert (nodes, edges) == causal.propagation(original, observed, graphs[::-1], roots)
    assert causal.propagation(original, original, graphs, set()) == (set(), set())


def test_wrong_cardinality_is_not_exact_or_an_all_root_hit():
    raw = np.zeros((2, 2, 18), dtype=int)
    raw[0, 0, :8] = design.old.counts({1, 4}, {1}, {4})
    raw[1, 0, :8] = design.old.counts({1, 4}, {1, 4, 5}, set())
    stats = causal.metrics(raw[:, :1])
    assert stats["exact"] == 0 and stats["all_roots"] == .5
    assert stats["precision"] == stats["recall"] == .75
    assert stats["top1"] is None
    with pytest.raises(ValueError):
        design.old.counts({1}, {1}, {1})


def test_proxy_observations_and_missing_latency():
    panel = np.zeros((180, 6))
    stack.record(panel[0], "source [time] front back 0/0/0/2/7 503 98")
    stack.record(panel[0], "worker ERROR failed")
    assert panel[0].tolist() == [1, 1, 1, 1, 7, 98]
    window = stack.window(panel[:60], panel[60:120])
    assert all(o.value is None for o in window.observations if o.unit == "ms")
    assert all(o.value == 0 for o in window.observations if o.unit == "count")


def test_abstention_cannot_improve_recall_or_drop_a_pair():
    result = stack.referral([None, None, .1, .9], .5)
    assert result["recall"] == .5 and result["abstention"] == .5
    assert result["f1"] == pytest.approx(2/3)
    assert result["selective_error"] == 0
    assert stack.referral([None, None], .5)["selective_error"] is None


def test_alert_already_active_at_injection_is_not_an_event_hit():
    flags = np.ones((1, 180), dtype=bool)
    result = stack.detection(np.ones((1, 180)), flags)
    assert result["hits"] == 0 and result["misses"] == result["outside"] == 1
