"""Exact cost of obtaining additional model-conditional repair evidence.

Read-only: this computes bounds without selecting an action, making an
observation, changing a certificate or inferring a physical cause. Costs are
fixed, additive and positive. Every *future* comparison is assumed definitive
and previous indeterminate observations cannot be retried.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations

from backend.evaluation.replay_frontier import (
    Outcome,
    Repair,
    RepairFrontier,
    assess_repair_frontier,
)


@dataclass(frozen=True)
class CostedReplayAssessment:
    frontier: RepairFrontier
    # (attainable best-case additional cost, optimal adaptive worst-case cost)
    # None = impossible in the best case, or not guaranteed in the worst.
    completion_cost_bounds: tuple[int | None, int | None]
    # Obtain at least one certified minimal repair *not* in the current
    # verified set, even when the whole alternative set cannot be resolved.
    new_witness_cost_bounds: tuple[int | None, int | None]


def assess_costed_replay(
    names: tuple[str, ...],
    obligations: tuple[str, ...],
    outcomes: Mapping[Repair, Outcome],
    costs: Mapping[Repair, int],
    *,
    max_width: int = 2,
) -> CostedReplayAssessment:
    """Compute sharp conditional bounds; never substitute budgets for evidence."""
    front = assess_repair_frontier(names, obligations, outcomes, max_width=max_width)
    rows = {
        frozenset(subset)
        for n in range(1, max_width + 1)
        for subset in combinations(names, n)
    }
    if (
        not isinstance(costs, Mapping)
        or len(costs) != len(rows)
        or any(type(k) is not frozenset or k not in rows for k in costs)
        or any(type(v) is not int or v <= 0 for v in costs.values())
    ):
        raise ValueError("declare a positive integer cost for every bounded comparison")
    lower, upper = front.completion_cost_bounds
    # Every inclusion-minimal unattempted row must be observed. Letting them
    # all succeed excludes their supersets; an all-failure continuation
    # instead requires all still-possible unattempted rows. Existing unknown
    # receipts retain the original verifier's impossibility bounds.
    completion = (
        None if lower is None else sum(costs[r] for r in front.mandatory_comparisons),
        None
        if upper is None
        else sum(costs[r] for r in front.possible_minimal if r not in outcomes),
    )
    verified = set(front.verified_minimal)
    hopeful: list[int] = []
    guaranteed: list[int] = []
    for candidate in front.possible_minimal:
        if candidate in verified:
            continue
        measured = candidate in outcomes
        if measured and not all(v is True for v in outcomes[candidate]):
            # A previously indeterminate row cannot itself become verified.
            continue
        members = sorted(candidate)
        proper = (
            frozenset(s) for n in range(len(members)) for s in combinations(members, n)
        )
        debt = 0
        for subset in proper:
            if subset not in outcomes:
                debt += costs[subset]
            elif False not in outcomes[subset]:
                break  # An indeterminate proper subset permanently blocks this proof.
        else:
            # Optimistic: all missing subsets fail and this row succeeds.
            hopeful.append(debt if measured else debt + costs[candidate])
            if measured:
                # A guarantee must also survive all-new-rows-fail. Thus some
                # previously observed success must have its entire subset debt
                # settled. Measuring its missing subsets in ascending width
                # attains that bound: the first success is itself a verified
                # minimal repair; if none succeed the known repair is verified.
                guaranteed.append(debt)
    return CostedReplayAssessment(
        front, completion, (min(hopeful, default=None), min(guaranteed, default=None))
    )
