"""Independent exhaustive-completion oracle and replay planner controls."""

from itertools import combinations, product

import pytest

from backend.evaluation.replay_frontier import assess_repair_frontier

NAMES = ("a", "b", "c")
GOALS = ("left", "right")
EMPTY = frozenset()


def key(*names):
    return frozenset(names)


def test_shared_sufficient_singleton_is_not_a_claim_of_physical_cause():
    result = assess_repair_frontier(
        NAMES, GOALS, {EMPTY: (False, False), key("a"): (True, True)}
    )
    assert result.verified_minimal == (key("a"),)
    assert result.status == "PARTIAL"
    assert key("a", "b") not in result.possible_minimal
    summary = result.to_summary()
    assert summary["observed_single_repairs"] == [["a"]]
    assert summary["observed_footprints"][0]["restored"] == ["left", "right"]
    assert summary["causal_certifications"] == [] and not summary["effects_authorized"]


def test_complementary_observations_prioritize_joint_replay_not_inferred_success():
    outcomes = {
        EMPTY: (False, False),
        key("b"): (True, False),
        key("c"): (False, True),
        key("a"): (False, False),
    }
    first = assess_repair_frontier(NAMES, GOALS, outcomes)
    assert not first.verified_minimal
    assert first.next_replay == key("b", "c")
    outcomes[key("b", "c")] = (True, True)
    result = assess_repair_frontier(NAMES, GOALS, outcomes)
    assert result.verified_minimal == (key("b", "c"),)
    assert result.to_summary()["observed_joint_repairs"] == [["b", "c"]]


def test_known_success_excludes_superset_from_minimality_even_when_superset_fails():
    outcomes = {
        EMPTY: (False, False),
        key("a"): (True, True),
        key("b"): (False, False),
        key("c"): (False, False),
    }
    outcomes[key("a", "b")] = (False, False)
    outcomes[key("b", "c")] = (False, False)
    result = assess_repair_frontier(NAMES, GOALS, outcomes, max_width=3)
    assert result.status == "COMPLETE"
    assert result.verified_minimal == result.possible_minimal == (key("a"),)
    assert result.next_replay is None


def test_unknown_subset_cannot_prove_joint_minimality():
    outcomes = {
        EMPTY: (False, False),
        key("a"): (True, None),
        key("b"): (False, True),
        key("a", "b"): (True, True),
    }
    result = assess_repair_frontier(("a", "b"), GOALS, outcomes)
    assert result.status == "PARTIAL"
    assert not result.verified_minimal
    assert set(result.possible_minimal) == {key("a"), key("a", "b")}
    assert result.next_replay is None
    assert result.minimum_width_bounds == (1, 2)
    assert result.to_summary()["next_step"] == "REVIEW_UNKNOWN_OBSERVATIONS"


def test_partial_observation_with_one_direct_failure_is_not_a_possible_repair():
    result = assess_repair_frontier(
        ("a", "b"), GOALS, {EMPTY: (False, False), key("a"): (False, None)}
    )
    assert key("a") not in result.possible_minimal
    assert result.incomplete_observations == 1
    assert not result.effects_authorized


def test_width_three_minimal_repair_needs_all_strict_subsets():
    outcomes = {
        frozenset(sel): (len(sel) == 3, len(sel) == 3)
        for w in range(4)
        for sel in combinations(NAMES, w)
    }
    result = assess_repair_frontier(NAMES, GOALS, outcomes, max_width=3)
    assert result.status == "COMPLETE"
    assert result.verified_minimal == (key("a", "b", "c"),)
    assert result.minimum_width_bounds == (3, 3)
    del outcomes[key("a", "b")]
    assert not assess_repair_frontier(
        NAMES, GOALS, outcomes, max_width=3
    ).verified_minimal


@pytest.mark.parametrize(
    "outcomes",
    [
        {EMPTY: (False, None)},
        {EMPTY: (True, True)},
        {EMPTY: (False, False), key("a"): (1, True)},
        {EMPTY: (False, False), key("x"): (True, True)},
        {EMPTY: (False, False), key("a"): (True,)},
        {EMPTY: (False, False), ("a",): (True, True)},
    ],
)
def test_invalid_or_unusable_baseline_and_rows_fail_closed(outcomes):
    with pytest.raises(ValueError):
        assess_repair_frontier(NAMES, GOALS, outcomes)


def test_all_small_nonmonotonic_partial_tables_against_exhaustive_completions():
    repairs = tuple(
        frozenset(selection)
        for width in (1, 2)
        for selection in combinations(NAMES, width)
    )
    truth_table = lambda table: {
        p
        for p, good in table.items()
        if good and not any(q < p and ok for q, ok in table.items())
    }
    for state in product((False, True, None), repeat=len(repairs)):
        partial = {EMPTY: (False,)}
        for repair, value in zip(repairs, state, strict=True):
            if value is not None:
                partial[repair] = (value,)
        expected = []
        unobserved = [i for i, v in enumerate(state) if v is None]
        for fill in product((False, True), repeat=len(unobserved)):
            complete = list(state)
            for i, value in zip(unobserved, fill, strict=True):
                complete[i] = value
            expected.append(
                truth_table({EMPTY: False, **dict(zip(repairs, complete, strict=True))})
            )
        actual = assess_repair_frontier(NAMES, ("one",), partial)
        assert set(actual.verified_minimal) == set.intersection(*expected)
        assert set(actual.possible_minimal) == set.union(*expected)
        minima = [
            min(map(len, alternatives), default=None) for alternatives in expected
        ]
        finite = [width for width in minima if width is not None]
        assert actual.minimum_width_bounds == (
            min(finite, default=None),
            max(finite) if finite and len(finite) == len(minima) else None,
        )
        if actual.next_replay is not None:
            assert (
                actual.next_replay not in partial
                and actual.next_replay in actual.possible_minimal
            )
        assert not actual.effects_authorized


def test_observationally_identical_failures_can_have_distinct_restoration_footprints():
    # Both local replay tables initially fail the same aggregate check.
    # Only actual per-obligation outcomes distinguish the next experiments.
    baseline = {EMPTY: (False, False)}
    only_aggregate = {**baseline, key("a"): (False, False), key("b"): (False, False)}
    complementary = {**baseline, key("a"): (True, False), key("b"): (False, True)}
    one = assess_repair_frontier(NAMES, GOALS, only_aggregate)
    two = assess_repair_frontier(NAMES, GOALS, complementary)
    assert not one.verified_minimal and not two.verified_minimal
    assert one.next_replay == key("c")
    assert two.next_replay == key("a", "b")
    assert (
        one.to_summary()["causal_certifications"]
        == two.to_summary()["causal_certifications"]
        == []
    )


def test_single_input_roster_and_default_width_support_exactly_one_comparison():
    result = assess_repair_frontier(("one",), ("goal",), {EMPTY: (False,)})
    assert result.next_replay == key("one")
    result = assess_repair_frontier(
        ("one",), ("goal",), {EMPTY: (False,), key("one"): (True,)}
    )
    assert result.status == "COMPLETE"
    assert result.verified_minimal == (key("one"),)
