"""Bounded, partial counterfactual repair evidence; never effect authority.

Use independently matched, isolated observations of the same input, reference,
and computation. A restored postcondition is not proof of physical causality.
The implementation assumes no monotonicity of repair success.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations

MAX_INPUTS = 16
MAX_OBLIGATIONS = 8
MAX_WIDTH = 3
Repair = frozenset[str]
Outcome = tuple[bool | None, ...]


@dataclass(frozen=True)
class RepairFrontier:
    status: str
    max_width: int
    verified_minimal: tuple[Repair, ...]
    possible_minimal: tuple[Repair, ...]
    next_replay: Repair | None
    excluded_count: int
    observations: int
    incomplete_observations: int
    minimum_width_bounds: tuple[int | None, int | None]
    # Observed restoration/regression footprints on individual postconditions,
    # not inferred success of unmeasured supersets or hidden physical roots.
    observed_footprints: tuple[
        tuple[Repair, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...
    ]

    # Exact additional-query bounds over arbitrary Boolean completions, under
    # the condition that future comparisons return definitive observations.
    # None means impossible (lower) or not guaranteed (upper). The bounds
    # never assume that an already-attempted unknown can be replayed.
    completion_cost_bounds: tuple[int | None, int | None]
    mandatory_comparisons: tuple[Repair, ...]
    irreducible_unknown_repairs: tuple[Repair, ...]

    def completion_budget_status(self, remaining: int) -> str:
        """Compare a declared query budget with sharp completion bounds."""
        if type(remaining) is not int or remaining < 0:
            raise ValueError("invalid remaining comparison budget")
        lower, upper = self.completion_cost_bounds
        if lower is None:
            return "IMPOSSIBLE_UNRESOLVED_OBSERVATION"
        if upper == 0:
            return "COMPLETE"
        if remaining < lower:
            return "INSUFFICIENT_BUDGET"
        if upper is not None and remaining >= upper:
            return "GUARANTEED_IF_DEFINITIVE"
        return "CONTINGENT"

    @property
    def effects_authorized(self) -> bool:
        return False

    def to_summary(self) -> dict:
        def ordered(repairs):
            return [sorted(repair) for repair in repairs]

        return {
            "status": self.status,
            "max_width": self.max_width,
            "verified_minimal": ordered(self.verified_minimal),
            "possible_minimal": ordered(self.possible_minimal),
            "next_replay": sorted(self.next_replay)
            if self.next_replay is not None
            else None,
            "observed_single_repairs": ordered(
                r for r in self.verified_minimal if len(r) == 1
            ),
            "observed_joint_repairs": ordered(
                r for r in self.verified_minimal if len(r) > 1
            ),
            "alternative_minimal_repairs_observed": len(self.verified_minimal) > 1,
            "unresolved_minimal_alternatives": len(self.possible_minimal)
            - len(self.verified_minimal),
            "next_step": (
                "REPLAY_UNTESTED_COMPARISON"
                if self.next_replay is not None
                else "REVIEW_UNKNOWN_OBSERVATIONS"
                if self.status == "PARTIAL"
                else "BOUNDED_FRONTIER_COMPLETE"
            ),
            "excluded_count": self.excluded_count,
            "observations": self.observations,
            "incomplete_observations": self.incomplete_observations,
            "minimum_width_bounds": list(self.minimum_width_bounds),
            "completion_cost_bounds": list(self.completion_cost_bounds),
            "mandatory_comparisons": ordered(self.mandatory_comparisons),
            "irreducible_unknown_repairs": ordered(self.irreducible_unknown_repairs),
            "completion_bound_assumption": "FUTURE_COMPARISONS_DEFINITIVE_NO_IMPLICIT_RETRIES",
            "observed_footprints": [
                {
                    "repair": sorted(repair),
                    "restored": list(restored),
                    "regressed": list(regressed),
                    "unknown": list(unknown),
                }
                for repair, restored, regressed, unknown in self.observed_footprints
            ],
            "scope": "MODEL_CONDITIONAL_MATCHED_LOCAL_REPLAY",
            "causal_certifications": [],
            "effects_authorized": self.effects_authorized,
        }


def _roster(names: tuple[str, ...], limit: int) -> bool:
    return (
        type(names) is tuple
        and 1 <= len(names) <= limit
        and all(
            type(name) is str
            and 0 < len(name) <= 128
            and name.strip() == name
            and name.isprintable()
            for name in names
        )
        and len(set(names)) == len(names)
    )


def _aggregate(outcome: Outcome) -> bool | None:
    # Any directly failed obligation disproves whole-recovery even if another
    # observation is missing. Unknown is never treated as affirmative success.
    if False in outcome:
        return False
    return True if all(value is True for value in outcome) else None


def assess_repair_frontier(
    names: tuple[str, ...],
    obligations: tuple[str, ...],
    outcomes: Mapping[Repair, Outcome],
    *,
    max_width: int = 2,
    allow_unverified_narrowing: bool = False,
) -> RepairFrontier:
    """Sharp inclusion-minimal repair envelope of a partially observed table.

    A repair is verified minimal iff every obligation succeeds and all proper
    subsets are observed to fail. It is possible iff it has not failed and no
    proper subset has succeeded. In the absence of assumptions relating
    different table rows these are exact bounds over arbitrary completions.

    Suggest only an unattempted comparison that can still be inclusion-minimal.
    First settle the smallest evidence debt of measured successful repairs
    (favoring comparisons shared by multiple proofs), then prioritize measured
    restoration footprints for speculative repairs.
    An observed successful subset excludes all its supersets from MINIMALITY,
    not from success. An attempted unknown result is never retried implicitly.

    When no unattempted ready comparison remains, every still-possible
    unattempted repair has an irreducible attempted-unknown strict subset.
    None can become verified by further comparisons. Stop by default rather
    than spend the query budget on non-certifying work. Explicit opt-in to
    unverified narrowing permits the legacy nonready comparisons, which can
    still prune possible alternatives but cannot establish a new minimal proof.
    """
    if not _roster(names, MAX_INPUTS) or not _roster(obligations, MAX_OBLIGATIONS):
        raise ValueError("invalid input or obligation roster")
    if type(max_width) is not int or not 1 <= max_width <= MAX_WIDTH:
        raise ValueError("invalid repair width")
    if type(allow_unverified_narrowing) is not bool:
        raise ValueError("invalid narrowing preference")
    universe = [
        frozenset(selection)
        for width in range(max_width + 1)
        for selection in combinations(sorted(names), width)
    ]
    allowed = set(universe)
    if not isinstance(outcomes, Mapping) or len(outcomes) > len(universe):
        raise ValueError("replay observation budget exceeded")
    for key, value in outcomes.items():
        if (
            type(key) is not frozenset
            or key not in allowed
            or type(value) is not tuple
            or len(value) != len(obligations)
            or any(item is not None and type(item) is not bool for item in value)
        ):
            raise ValueError("invalid matched replay observation")
    baseline = outcomes.get(frozenset())
    if (
        baseline is None
        or any(value is None for value in baseline)
        or _aggregate(baseline) is not False
    ):
        raise ValueError("complete observed failing baseline required")

    aggregate = {key: _aggregate(value) for key, value in outcomes.items()}
    verified, possible = [], []
    mandatory, blocked_unknown = [], []
    unobserved_count = 0
    has_unknown = False
    ready: list[tuple[int, int, tuple[str, ...], Repair]] = []
    # Evidence debt for already-observed successful repairs. A missing proper
    # subset may certify that repair's minimality, refute its minimality by
    # succeeding, or establish a smaller repair. Count how many such proofs
    # each comparison can advance and their shortest remaining debt.
    certificate_debt: dict[Repair, tuple[int, int]] = {}
    for repair in universe[1:]:
        if aggregate.get(repair) is False:
            continue
        proper = (
            frozenset(subset)
            for width in range(len(repair))
            for subset in combinations(sorted(repair), width)
        )
        subsets = tuple(proper)
        smaller = [aggregate.get(subset) for subset in subsets]
        if True in smaller:
            continue
        possible.append(repair)
        missing = [subset for subset in subsets if subset not in outcomes]
        # An unattempted row with no unattempted proper subset cannot be
        # excluded by any future successful comparison other than itself.
        # Thus every feasible complete frontier must measure it. Conversely,
        # if all such inclusion-minimal unattempted rows succeed, their
        # supersets are excluded and only irreducible unknown rows can block
        # completeness. These give a sharp optimistic bound. With no
        # attempted unknown, all remaining unattempted rows could fail, so
        # their number is a sharp worst-case bound.
        if repair not in outcomes:
            unobserved_count += 1
            if not missing:
                mandatory.append(repair)
        elif aggregate[repair] is None:
            has_unknown = True
            if not missing:
                blocked_unknown.append(repair)
        if aggregate.get(repair) is True:
            if all(value is False for value in smaller):
                verified.append(repair)
            elif missing and all(
                subset not in outcomes or aggregate[subset] is False
                for subset in subsets
            ):
                # Do not implicitly retry an attempted unknown observation.
                # Such an observation still blocks a proof even if every
                # unattempted subset is measured next.
                for subset in missing:
                    best, shared = certificate_debt.get(subset, (len(missing), 0))
                    certificate_debt[subset] = (min(best, len(missing)), shared + 1)
        if repair not in outcomes and all(value is False for value in smaller):
            # Complementary measured restoration footprints are a scheduling
            # hint ONLY. The joint result must still be executed and observed:
            # interventions may interfere, and there is no monotonicity.
            coverage = {
                goal
                for subset in subsets
                if subset in outcomes
                for goal, old, value in zip(
                    obligations, baseline, outcomes[subset], strict=True
                )
                if old is False and value is True
            }
            ready.append((-len(coverage), len(repair), tuple(sorted(repair)), repair))
    footprint = []
    for repair in universe[1:]:
        outcome = outcomes.get(repair)
        if outcome is None:
            continue
        footprint.append(
            (
                repair,
                tuple(
                    name
                    for name, old, new in zip(
                        obligations, baseline, outcome, strict=True
                    )
                    if old is False and new is True
                ),
                tuple(
                    name
                    for name, old, new in zip(
                        obligations, baseline, outcome, strict=True
                    )
                    if old is True and new is False
                ),
                tuple(
                    name
                    for name, new in zip(obligations, outcome, strict=True)
                    if new is None
                ),
            )
        )
    complete = verified == possible
    # Prefer settling evidence debt for measured restorations to discovering
    # speculative new restorations. The smallest-width missing subset of a
    # debt-bearing repair is ready, since no attempted-unknown subset can
    # participate in the debt calculation. Choose only ready comparisons so
    # success also establishes minimality for the comparison itself.
    debt_ready = [
        (certificate_debt[entry[-1]][0], -certificate_debt[entry[-1]][1], *entry)
        for entry in ready
        if entry[-1] in certificate_debt
    ]
    return RepairFrontier(
        status=("NO_BOUNDED_REPAIR" if not possible else "COMPLETE")
        if complete
        else "PARTIAL",
        max_width=max_width,
        verified_minimal=tuple(verified),
        possible_minimal=tuple(possible),
        next_replay=(
            min(debt_ready)[-1]
            if debt_ready
            else min(ready)[-1]
            if ready
            else next((repair for repair in possible if repair not in outcomes), None)
            if allow_unverified_narrowing
            else None
        ),
        excluded_count=len(universe) - 1 - len(possible),
        observations=len(outcomes),
        incomplete_observations=sum(
            any(item is None for item in value) for value in outcomes.values()
        ),
        minimum_width_bounds=(
            min(map(len, possible), default=None),
            min(
                (len(key) for key, value in aggregate.items() if value is True),
                default=None,
            ),
        ),
        observed_footprints=tuple(footprint),
        completion_cost_bounds=(
            None if blocked_unknown else len(mandatory),
            None if has_unknown else unobserved_count,
        ),
        mandatory_comparisons=tuple(mandatory),
        irreducible_unknown_repairs=tuple(blocked_unknown),
    )
