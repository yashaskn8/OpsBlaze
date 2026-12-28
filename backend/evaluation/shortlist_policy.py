"""Keep the incumbent shortlist and coverage when an experimental reranker disagrees."""

from __future__ import annotations

from collections.abc import Sequence

from backend.evaluation.causal_evidence_contract import valid_identifier


def guarded_shortlist(
    incumbent: Sequence[str], proposed_first: str | None, *, proposer_abstains: bool
) -> tuple[str, ...]:
    """A challenger can only move an already displayed candidate to the front.

    No score, label, scenario ID, benchmark-specific rule or training examples are used.
    The caller must retain the original abstention decision; this is not a confidence estimator.
    """
    if (
        isinstance(incumbent, (str, bytes))
        or len(incumbent) > 3
        or not all(valid_identifier(x) for x in incumbent)
    ):
        raise ValueError("invalid incumbent shortlist")
    if len(set(incumbent)) != len(incumbent) or type(proposer_abstains) is not bool:
        raise ValueError("ambiguous incumbent shortlist or challenger decision")
    if proposed_first is not None and not valid_identifier(proposed_first):
        raise ValueError("invalid challenger candidate")
    initial = tuple(incumbent)
    if proposer_abstains or proposed_first is None or proposed_first not in initial:
        return initial
    return (proposed_first, *(s for s in initial if s != proposed_first))
