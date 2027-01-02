"""Exhaustive finite oracle for replay-completion economics and proof stopping."""
from itertools import combinations, product

import pytest

from backend.evaluation.replay_frontier import assess_repair_frontier

EMPTY = frozenset()
NAMES = ("a", "b", "c")
REPAIRS = tuple(
    frozenset(selection)
    for width in (1, 2)
    for selection in combinations(NAMES, width)
)
MISSING = object()


def completion_oracle(partial):
    # The observations are fixed; the unobserved and attempted-unknown
    # aggregates can be completed arbitrarily. No scheduler or frontier
    # implementation is used to compute these bounds.
    missing = set(REPAIRS) - partial.keys()
    unknown = {r for r, v in partial.items() if v is None}
    finite, impossible = [], False
    variables = tuple(missing | unknown)
    for values in product((False, True), repeat=len(variables)):
        complete = {**partial, **dict(zip(variables, values, strict=True))}
        success = {r for r, v in complete.items() if v is True}
        # An attempted unknown with no successful strict subset remains a
        # possible minimal repair forever, even if it would physically fail.
        if any(not any(s < q for s in success) for q in unknown):
            impossible = True
            continue
        # Every missing row without a successful strict subset must be
        # independently observed before the entire frontier can be settled.
        finite.append({r for r in missing if not any(s < r for s in success)})
    return (
        min(map(len, finite), default=None),
        None if impossible else max(map(len, finite), default=0),
        set.intersection(*finite) if finite else None,
    )


def test_cost_bounds_are_exact_for_every_small_partial_frontier():
    for values in product((False, True, None, MISSING), repeat=len(REPAIRS)):
        partial = {EMPTY: False, **{r: v for r, v in zip(REPAIRS, values, strict=True) if v is not MISSING}}
        result = assess_repair_frontier(NAMES, ("obligation",), {r: (v,) for r, v in partial.items()})
        lower, upper, mandatory = completion_oracle(partial)
        assert result.completion_cost_bounds == (lower, upper), partial
        if mandatory is not None:
            assert set(result.mandatory_comparisons) == mandatory, partial
        assert not result.effects_authorized
        if lower is None:
            assert result.irreducible_unknown_repairs
            assert result.completion_budget_status(99) == "IMPOSSIBLE_UNRESOLVED_OBSERVATION"
        else:
            if lower > 0:
                assert result.completion_budget_status(lower - 1) == "INSUFFICIENT_BUDGET"
            if upper == 0:
                assert result.completion_budget_status(0) == "COMPLETE"
            elif upper is not None:
                assert result.completion_budget_status(upper) == "GUARANTEED_IF_DEFINITIVE"
            if upper is None or upper > lower:
                assert result.completion_budget_status(lower) == "CONTINGENT"


def test_irreducible_unknown_stops_noncertifying_work_and_keeps_opt_in():
    a, b, c = (frozenset((name,)) for name in NAMES)
    trace = {EMPTY: (False,), a: (None,), b: (False,), c: (False,), b | c: (True,)}
    result = assess_repair_frontier(NAMES, ("availability",), trace)
    assert result.verified_minimal == (b | c,)
    assert result.completion_cost_bounds == (None, None)
    assert result.irreducible_unknown_repairs == (a,)
    assert result.next_replay is None
    assert result.to_summary()["next_step"] == "REVIEW_UNKNOWN_OBSERVATIONS"
    narrowing = assess_repair_frontier(NAMES, ("availability",), trace, allow_unverified_narrowing=True)
    assert narrowing.next_replay in {a | b, a | c}
    assert narrowing.verified_minimal == result.verified_minimal
    assert narrowing.possible_minimal == result.possible_minimal


def test_unknown_with_unattempted_proper_subset_can_be_resolved_conditionally():
    a, b, c = (frozenset((name,)) for name in NAMES)
    trace = {EMPTY: (False,), a | b: (None,), b: (False,), c: (True,)}
    result = assess_repair_frontier(NAMES, ("availability",), trace)
    assert result.mandatory_comparisons == (a,)
    assert result.completion_cost_bounds == (1, None)
    assert not result.irreducible_unknown_repairs
    assert result.next_replay == a
    trace[a] = (True,)
    complete = assess_repair_frontier(NAMES, ("availability",), trace)
    assert complete.completion_cost_bounds == (0, 0)
    assert set(complete.verified_minimal) == {a, c}


@pytest.mark.parametrize("invalid", [-1, True, 1.1, "1"])
def test_budget_requires_nonnegative_integer(invalid):
    result = assess_repair_frontier(NAMES, ("availability",), {EMPTY: (False,)})
    with pytest.raises(ValueError):
        result.completion_budget_status(invalid)
