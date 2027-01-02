"""Contrast measurable effects of caller propagation, background faults and censoring."""

import math

import pytest

from backend.evaluation.failure_origin import collect_requests, rank_origins, upper_tail


def records(prefix, *, failed=False, split=False, missing=False):
    result = []
    for i in range(60):
        trace = prefix + str(i)
        failure = failed and i % 2 == 0
        status = "ERROR" if failure else "UNSET"
        result.extend(
            [
                (trace, "r", None, "api", "request", 1, 100, status),
                (trace, "w", "r", "worker", "load", 1.00001, 80, status),
                (
                    trace,
                    "c",
                    "w",
                    "cleanup",
                    "close",
                    1.00002,
                    10,
                    "ERROR" if i % 5 else "UNSET",
                ),
            ]
        )
        if split:
            result.append((trace, "d", "r", "peer", "fetch", 1.00003, 10, status))
    return [r for r in result if not (missing and r[1] == "w")]


def test_recovered_child_is_not_the_origin_of_an_unrelated_failure():
    before = collect_requests(records("before"))
    rows = records("new", failed=True)
    after = collect_requests(reversed(rows + rows))
    assert rank_origins(before, after) == [("worker", 30)]
    assert not rank_origins(before, collect_requests(records("control")))
    assert not rank_origins(
        before, collect_requests(records("new", failed=True, split=True))
    )


def test_missing_ancestry_unmatched_routes_and_reused_traces_cannot_certify():
    before = collect_requests(records("a"))
    assert not rank_origins(
        before, collect_requests(records("b", failed=True, missing=True))
    )
    changed = [
        (t, k, p, s, op + "2", start, dur, st)
        for t, k, p, s, op, start, dur, st in records("b", failed=True)
    ]
    assert not rank_origins(before, collect_requests(changed))
    with pytest.raises(ValueError, match="overlap"):
        rank_origins(before, before)
    with pytest.raises(ValueError, match="budget"):
        collect_requests(records("x"), max_rows=4)


def test_conditional_tail_matches_enumeration():
    for n in range(1, 8):
        for m in range(1, 8):
            for a in range(n + 1):
                for b in range(m + 1):
                    exact = sum(
                        math.comb(n, k) * math.comb(m, a + b - k)
                        for k in range(a, min(a + b, n) + 1)
                    ) / math.comb(n + m, a + b)
                    assert upper_tail(a, b, n, m) == pytest.approx(exact)


def test_equal_endpoints_survive_representation_error_but_real_overrun_is_excluded():
    root = ("t", "r", None, "gateway", "call", 0.009, 1000, "ERROR")
    child = ("t", "k", "r", "worker", "call", 0.010, 0, "ERROR")
    assert len(collect_requests([root, child])) == 1
    assert not collect_requests([root, (*child[:6], 0.001, "ERROR")])


def test_without_background_for_a_downstream_error_do_not_blame_the_caller():
    new = [
        (t, k, p, s, op, start, dur, "ERROR")
        for t, k, p, s, op, start, dur, _ in records("b")
    ]
    assert not rank_origins(collect_requests(records("a")), collect_requests(new))


def test_incomplete_or_inconsistent_inputs_do_not_become_scores():
    rows = records("old")
    bad = (*rows[0][:-1], "ERROR")
    with pytest.raises(ValueError, match="ambiguous"):
        collect_requests(rows + [bad])
    with pytest.raises(ValueError, match="denominator"):
        upper_tail(11, 0, 10, 40)
    assert not collect_requests([rows[0], ("old0", "c", "r", "c", "x", 4, 10, "ERROR")])


def test_new_origin_can_replace_a_chronic_one_without_increasing_the_total_error_rate():
    from backend.evaluation.failure_origin import rank_changed_origins

    old = records("a", failed=True)
    new = records("b", failed=True)
    # Keep all entry errors. Before, the errors escape only at the caller.
    baseline = collect_requests([(*r[:-1], "UNSET") if r[1] == "w" else r for r in old])
    current = collect_requests(new)
    assert not rank_origins(baseline, current)
    assert rank_changed_origins(baseline, current)[0][0] == "worker"
    assert rank_changed_origins(current, baseline)[0][0] == "api"
    assert not rank_changed_origins(
        current, collect_requests(records("c", failed=True))
    )


def test_background_jump_cannot_be_mistaken_for_a_propagating_child():
    from backend.evaluation.failure_origin import rank_changed_origins

    def phase(prefix, later):
        rows = []
        for i in range(160):
            # Independent of the child within each period. Both rates rise.
            trace = prefix + str(i)
            root_error = i % 5 < (4 if later else 1)
            handled = i // 5 < (28 if later else 4)
            rows.extend(
                [
                    (
                        trace,
                        "r",
                        None,
                        "entry",
                        "work",
                        1,
                        100,
                        "ERROR" if root_error else "UNSET",
                    ),
                    (
                        trace,
                        "c",
                        "r",
                        "auxiliary",
                        "work",
                        1,
                        10,
                        "ERROR" if handled else "UNSET",
                    ),
                ]
            )
        return collect_requests(rows)

    ref, inc = phase("old", False), phase("new", True)
    assert rank_changed_origins(ref, inc)[0][0] == "auxiliary"
    assert rank_changed_origins(ref, inc, separate_background=True)[0][0] == "entry"


def test_traffic_redistribution_is_not_a_new_fault_within_either_fixed_path():
    from backend.evaluation.failure_origin import rank_changed_origins

    def traffic(prefix, high_volume, worsened=False):
        rows = []
        for i in range(400):
            trace = prefix + str(i)
            high = i < high_volume
            code = "ERROR" if high and i % 10 < (9 if worsened else 4) else "UNSET"
            rows.extend(
                [
                    (trace, "r", None, "gateway", "call", 1, 100, code),
                    (trace, "p", "r", "tier", "write" if high else "read", 1, 50, code),
                ]
            )
        return collect_requests(rows)

    ref, inc = traffic("old", 80), traffic("new", 320)
    assert rank_changed_origins(ref, inc, separate_background=True)[0][0] == "tier"
    assert not rank_changed_origins(
        ref, inc, separate_background=True, fixed_paths=True
    )
    assert (
        rank_changed_origins(
            ref, traffic("new", 320, True), separate_background=True, fixed_paths=True
        )[0][0]
        == "tier"
    )
