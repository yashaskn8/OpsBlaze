import itertools
import numpy as np

from scripts.genesis22_resource_read import (
    plan,
    read_partition,
    revise,
    summary,
    worlds,
)


def test_source_free_confounded_resource_and_discriminating_read():
    w = worlds(
        [[[1, 0], [0, 1]]],
        [None, None],
        [None, None],
        [1, 1],
        max_strength=1,
        max_faults=1,
        drift_bounds=(0, 0),
    )
    assert summary(w)["exposure_sets"] == 3
    menu = [("resource", 0, 1), ("resource", 1, 1)]
    p = plan(w, menu)
    assert p["worst_exposure"] == 2
    assert revise(w, ("resource", 0), 1)["exact_exposure"] == (0,)
    assert revise(w, ("resource", 0), 7)["status"] == "inconsistent"


def test_observational_alias_preserves_origins_and_exposure():
    w = worlds(
        [[[1, 1], [0, 0]]],
        [None, None],
        [(1, 1), (0, 0)],
        [1, 1],
        max_strength=1,
        drift_bounds=(0, 0),
    )
    a = summary(w)
    assert a["exact_exposure"] == (0,) and a["exact_origin"] is None
    p = plan(w, [("service", 0, 1), ("resource", 0, 1)])
    assert p["recommended"] == ("resource", 0)


def test_budget_incomplete_never_returns_partial():
    w = worlds([[[1, 1, 1]]], [None] * 3, [None], [1], max_strength=2, budget=1)
    assert w is None and summary(w)["status"] == "incomplete"
    assert plan(w, [("resource", 0, 1)])["recommended"] is None


def test_independent_small_world_exhaustion():
    rng = np.random.default_rng(45)
    for _ in range(32):
        matrices = rng.integers(0, 2, size=(2, 3, 3)).tolist()
        rb = [None, (-1, 2), None]
        sb = [None, None, (-1, 3)]
        threshold = (1, 2, 1)
        actual = worlds(
            matrices, rb, sb, threshold, max_strength=2, drift_bounds=(-1, 1)
        )
        expected = set()
        for mat, q, d in itertools.product(
            matrices, itertools.product(range(3), repeat=3), range(-1, 2)
        ):
            if np.count_nonzero(q) > 2:
                continue
            e = np.array(mat) @ q
            r = tuple(v + d for v in q)
            s = tuple(v + d for v in e)
            if not -1 <= r[1] <= 2 or not -1 <= s[2] <= 3:
                continue
            expected.add(
                (tuple(np.flatnonzero(e >= threshold)), tuple(np.flatnonzero(q)), r, s)
            )
        observed = {
            (w.exposure, w.origin, w.resource_values, w.service_values) for w in actual
        }
        assert observed == expected


def test_strategy_matches_independent_partition_minimax():
    w = worlds(
        [[[1, 0, 1], [1, 1, 0], [0, 1, 1]]],
        [None] * 3,
        [None] * 3,
        [1, 1, 2],
        max_strength=2,
    )
    menu = [(kind, i, 1) for kind in ("resource", "service") for i in range(3)]
    d = plan(w, menu)

    def score(read):
        groups = {}
        for a in w:
            value = (a.resource_values if read[0] == "resource" else a.service_values)[
                read[1]
            ]
            groups.setdefault(value, set()).add(a.exposure)
        return max(map(len, groups.values()))

    assert score(d["recommended"]) == min(score(x[:2]) for x in menu)
    for val, group in read_partition(w, d["recommended"]).items():
        result = revise(w, d["recommended"], val)
        assert result["exposure_sets"] == len({w.exposure for w in group})
