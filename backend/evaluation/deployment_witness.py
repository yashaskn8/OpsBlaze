"""Optional, label-blind host/workload attribution for a supplied deployment inventory.

Require evidence on the proposed winner and corroborating independently observed children.
No known owner, no observed sibling, or no evidence means no reordering or confidence claim.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from backend.evaluation.causal_evidence_contract import (
    MAX_ENTITIES,
    resolve_metric_entity,
    valid_identifier,
    validate_metric_input,
)

_WINDOW_MIN = 5
_HOT = 3.0
_QUIET = 1.0


@dataclass(frozen=True, slots=True)
class Witness:
    kind: str
    owner: str
    workload: str
    independent_children: int


def _intensity(pre: list[float], post: list[float]) -> float:
    base = median(pre)
    scale = max(1.4826 * median(abs(x - base) for x in pre), 0.05 * abs(base), 1e-6)
    early = median(post[:3]) - base
    late = median(post) - base
    if early * late <= 0:
        return 0.0
    return min(abs(early), abs(late)) / scale


def reorder(
    incumbent: list[str],
    series: dict[str, tuple[list[float], list[float]]],
    inventory: list[tuple[str, str]],
) -> tuple[list[str], Witness | None]:
    """Produce a permutation of the incumbent; inference consumes no root, timestamp or case metadata."""
    validate_metric_input(incumbent, series)
    if not isinstance(inventory, (tuple, list)) or len(inventory) > 4 * MAX_ENTITIES:
        raise ValueError("invalid RCA deployment inventory")
    owners: dict[str, str] = {}
    children: dict[str, set[str]] = defaultdict(set)
    for row in inventory:
        if (
            not isinstance(row, (tuple, list))
            or len(row) != 2
            or not all(valid_identifier(x) for x in row)
        ):
            raise ValueError("invalid RCA deployment owner-workload pair")
        owner, child = row
        if owner == child or owners.get(child, owner) != owner:
            raise ValueError("inconsistent RCA deployment ownership")
        owners[child] = owner
        children[owner].add(child)
    if owners.keys() & children.keys():
        raise ValueError("deployment witness requires one explicit host-workload layer")
    if not incumbent or not owners:
        return list(incumbent), None
    nodes = set(incumbent)
    scores: dict[str, float] = {}
    for name, (pre, post) in series.items():
        svc = resolve_metric_entity(name, nodes)
        if svc in nodes and min(len(pre), len(post)) >= _WINDOW_MIN:
            scores[svc] = max(scores.get(svc, 0.0), _intensity(pre, post))
    current = incumbent[0]
    parent = owners.get(current)
    top_three = set(incumbent[:3])
    if (
        parent in top_three
        and scores.get(parent, 0.0) >= _HOT
        and scores.get(current, 0.0) >= _HOT
    ):
        hot = sum(scores.get(child, 0.0) >= _HOT for child in children[parent])
        if hot >= 2:
            return [parent, *(s for s in incumbent if s != parent)], Witness(
                "shared_host", parent, current, hot
            )
    if current in children and current in scores and scores[current] < _QUIET:
        seen = [child for child in children[current] if child in scores]
        hot = [child for child in seen if scores[child] >= _HOT]
        if (
            len(hot) == 1
            and hot[0] in top_three
            and any(scores[child] < _QUIET for child in seen if child != hot[0])
        ):
            child = hot[0]
            return [child, *(s for s in incumbent if s != child)], Witness(
                "isolated_workload", current, child, len(seen)
            )
    return list(incumbent), None
