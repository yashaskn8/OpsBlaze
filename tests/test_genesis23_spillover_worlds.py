"""Native exact-world verification without third-party systems."""

import itertools

import numpy as np

from scripts.genesis23_spillover_worlds import (
    filter_worlds,
    plan,
    summary,
    worlds,
)


def test_shared_demand_and_spillover_distinct_from_direct_exposure():
    w = worlds(
        [[[1, 0], [0, 1]]],
        [(0, 1, 1)],
        [(3, 3), (1, 1)],
        [(3, 3), (2, 2)],
        [(2, 2), (0, 0)],
        [1, 1],
        max_strength=2,
        node_drift=(1, 1),
        service_drift=(1, 1),
    )
    # service1 observed two ticks from healthy 1 + bounded upstream spill 1,
    # not direct host pressure.
    a = summary(w)
    assert a["exact_exposure"] == (0,) and a["exact_origin"] == (0,)


def test_null_healthy_shared_demand_is_not_two_faults():
    w = worlds([[[1, 0], [0, 1]]], [], [(2, 2)] * 2, [(2, 2)] * 2, [(0, 0)] * 2, [1, 1])
    assert summary(w)["exact_exposure"] == ()
    assert summary(w)["exact_origin"] == ()


def test_two_possible_topologies_preserve_membership_ambiguity():
    a = [[[1, 0], [0, 1]], [[0, 1], [1, 0]]]
    w = worlds(a, [], [None] * 2, [None] * 2, [(2, 2), (0, 0)], [1, 1], max_strength=2)
    s = summary(w)
    assert s["exact_origin"] == (0,) and s["exact_exposure"] is None
    assert s["possible_exposure"] == (0, 1) and s["necessary_exposure"] == ()


def test_service_interval_narrows_after_real_read():
    w = worlds(
        [[[1, 0], [0, 1]]],
        [(0, 1, 2)],
        [None] * 2,
        [None] * 2,
        [(2, 2), (0, 0)],
        [1, 1],
        max_strength=2,
        service_drift=(0, 0),
    )
    conditioned = filter_worlds(w, ("service", 1), 1)
    assert conditioned and all(v.service_intervals[1] == (1, 1) for v in conditioned)
    assert summary(filter_worlds(w, ("service", 1), 9))["status"] == "inconsistent"


def test_budget_incomplete_not_empty_world_proof():
    a = worlds([[[1, 1, 1]]], [], [None] * 3, [None], [None] * 3, [1], budget=1)
    assert a is None and summary(a)["status"] == "incomplete"
    assert plan(a, [("node", 0, 1)])["recommended"] is None


def test_small_world_model_matches_explicit_spill_drift_enumeration():
    rng = np.random.default_rng(60)
    for _ in range(20):
        matrices = rng.integers(0, 2, size=(2, 3, 2)).tolist()
        edges = [(0, 1, 1), (1, 2, 2)]
        nb = [None, (0, 3)]
        sb = [None, (0, 3), (-1, 4)]
        rb = [None, None]
        th = (1, 2, 1)
        result = worlds(
            matrices,
            edges,
            nb,
            sb,
            rb,
            th,
            max_strength=2,
            node_drift=(0, 1),
            service_drift=(0, 1),
            drift_difference=(0, 1),
        )
        expected = set()
        for m, q, d, e in itertools.product(
            matrices, itertools.product(range(3), repeat=2), range(2), range(2)
        ):
            if not 0 <= e - d <= 1:
                continue
            physical = np.array(m) @ q
            node = tuple(v + d for v in q)
            if not 0 <= node[1] <= 3:
                continue
            caps = (0, int(physical[0]) // 2, int(physical[1]))
            for extra in itertools.product(*(range(c + 1) for c in caps)):
                service = tuple(
                    int(v + e + s) for v, s in zip(physical, extra, strict=True)
                )
                if not 0 <= service[1] <= 3 or not -1 <= service[2] <= 4:
                    continue
                expected.add(
                    (
                        tuple(np.flatnonzero(physical >= th)),
                        tuple(np.flatnonzero(q)),
                        q,
                        node,
                        service,
                    )
                )
        actual = set()
        for w in result:
            for value in itertools.product(
                *(range(lo, hi + 1) for lo, hi in w.service_intervals)
            ):
                actual.add(
                    (w.exposure, w.origin, w.resource_values, w.node_values, value)
                )
        assert actual == expected


def test_read_policy_matches_bruteforce_worst_exposure_after_two():
    w = worlds(
        [[[1, 0, 1], [0, 1, 1], [1, 0, 0]]],
        [(0, 1, 1)],
        [None] * 3,
        [None] * 3,
        [None] * 3,
        [1, 1, 2],
        max_strength=2,
        node_drift=(0, 1),
        service_drift=(0, 1),
    )
    menu = [
        ("resource", 0, 1),
        ("resource", 1, 1),
        ("node", 2, 1),
        ("service", 0, 1),
        ("service", 1, 1),
    ]
    p = plan(w, menu, max_cost=2)

    def branches(ws, r):
        from scripts.genesis23_spillover_worlds import interval

        outcomes = {
            v for a in ws for v in range(interval(a, r)[0], interval(a, r)[1] + 1)
        }
        return [filter_worlds(ws, r, v) for v in outcomes]

    def brute(ws, choices, left):
        if not choices or left == 0:
            return summary(ws)["exposure_sets"]
        return min(
            max(
                brute(sub, [x for x in choices if x != r], left - 1)
                for sub in branches(ws, r)
            )
            for r in choices
        )

    assert p["worst_exposure"] == brute(w, [r[:2] for r in menu], 2)
    assert p["worst_exposure"] <= p["baseline_worst_exposure"]
