"""Execution evidence must identify disappearance, not merely less traffic."""

import subprocess
import sys

import pytest

from backend.investigator.execution_path import path_window, rank_path_loss


def test_importing_rankers_preserves_host_csv_policy():
    # Exercise module initialization before pytest's import cache can hide it.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import csv; csv.field_size_limit(123456); import scripts.omega4_nezha; "
                "assert csv.field_size_limit() == 123456"
            ),
        ],
        check=True,
        timeout=30,
    )


def observations(prefix, missing=(), disconnected=False, quiet=False):
    spans, sites = [], []
    for i in range(48):
        t = f"{prefix}-{i}"
        spans.extend(
            [
                (t, "a", "", "api", "reserve"),
                (t, "b", "" if disconnected else "a", "db", "write"),
            ]
        )
        for key, service in (("a", "api"), ("b", "db")):
            if not quiet or service != "db":
                sites.append((t, key, service, "start"))
                if service not in missing:
                    sites.append((t, key, service, "complete"))
    return spans, sites


def test_path_link_distinguishes_propagation_and_unresolved_siblings():
    before = path_window(*observations("base"))
    after = path_window(*observations("now", ("api", "db")))
    assert rank_path_loss(before, after)[0][0] == "db"
    siblings = path_window(*observations("now", ("api", "db"), disconnected=True))
    assert not rank_path_loss(before, siblings)


def test_collector_loss_and_unmatched_log_do_not_assign_a_service():
    before = path_window(*observations("base"))
    spans, sites = observations("now", quiet=True)
    sites.extend((f"now-{i}", "a", "db", "start") for i in range(48))
    assert not rank_path_loss(before, path_window(spans, sites))
    assert not rank_path_loss(before, path_window(spans, []))
    with pytest.raises(ValueError, match="overlap"):
        rank_path_loss(before, before)


def test_duplicates_conflicts_and_cross_trace_reuse():
    spans, sites = observations("base")
    before = path_window(spans, sites)
    assert before == path_window(spans[::-1] + spans, sites + sites)
    conflict = ("base-1", "b", "", "unrelated", "other")
    assert path_window([conflict, *spans], sites) == path_window(
        spans + [conflict], sites
    )
    assert not rank_path_loss(before, path_window(*observations("now")))


def test_operation_shift_is_not_a_missing_execution_step():
    def mix(prefix, n):
        spans, sites = [], []
        for i in range(100):
            route = "book" if i < n else "quote"
            trace = prefix + str(i)
            spans.append((trace, "s", "", "app", route))
            sites.append((trace, "s", "app", route))
        return path_window(spans, sites)

    assert not rank_path_loss(mix("before", 90), mix("now", 10))


def test_switch_requires_both_arms_in_one_operation():
    from scripts.titan_path_switch import rank_switch

    before = path_window(*observations("old"))
    spans, sites = observations("live", ("db",))
    assert not rank_switch(before, path_window(spans, sites))
    unrelated = [(f"live-{i}", "a", "api", "fallback") for i in range(48)]
    assert not rank_switch(before, path_window(spans, sites + unrelated))
    novel = [(f"live-{i}", "b", "db", "rollback") for i in range(48)]
    assert rank_switch(before, path_window(spans, sites + novel))[0][0] == "db"


def test_cycles_cannot_establish_which_service_propagated_the_fault():
    before = path_window(*observations("old"))
    spans, sites = observations("live", ("api", "db"))
    cycle = [(t, k, "b" if k == "a" else "a", s, op) for t, k, _, s, op in spans]
    after = path_window(cycle, sites)
    assert not after.links
    assert not rank_path_loss(before, after)


def test_onset_uses_span_time_and_discards_crossing_traces(monkeypatch):
    from scripts import omega4_nezha as replay

    def read(dt, kind, fetch):
        if dt.minute != 0:
            return
        for key, start, end in (("before", -2, -1), ("cross", -1, 1), ("now", 0, 2)):
            row = {"TraceID": key, "SpanID": "s", "PodName": "worker"}
            if kind == "trace":
                yield dict(
                    row,
                    ParentID="",
                    OperationName="work",
                    StartTimeUnixNano=start,
                    EndTimeUnixNano=end,
                )
            else:
                yield dict(
                    row,
                    TimeUnixNano=start,
                    Log='{"log":"00:00:00.000 INFO  w.Work#1 TraceID: x"}',
                )
                yield dict(row, TimeUnixNano=start, Log="ERROR w.Work#2 TraceID: x")

    monkeypatch.setattr(replay, "_read", read)
    before, after = replay.windows(0)
    assert before.hits == {(("worker", "work", ""), "w.Work#1"): {"before"}}
    assert after.hits == {(("worker", "work", ""), "w.Work#1"): {"now"}}


def test_latency_guard_preserves_original_selector():
    from scripts.omega3_nezha import _latency_hypothesis

    assert not _latency_hypothesis({"edge_hypotheses": []})
    assert not _latency_hypothesis({"edge_hypotheses": [{"rtt_delta_ms": 49.9}]})
    assert _latency_hypothesis({"edge_hypotheses": [{"rtt_delta_ms": 50.0}]})
