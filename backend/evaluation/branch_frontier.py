"""Conditional, read-only multi-branch endpoint evidence with explicit censoring.

The caller must establish the fixed request plan and request inventory
independently of the retained spans. A digest or a caller assertion is not
proof of actual completeness. This module does not certify causes or effects.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.evaluation.failure_origin import _request, upper_tail
from backend.evaluation.observed_spans import MAX_ROWS, SpanRow, observe_spans

PlanSlot = tuple[str, str | None, str, str]
MAX_REQUESTS = 50_000
MAX_PLAN_SLOTS = 256
MAX_COHORTS = 256


@dataclass
class _Cohort:
    services: set[str]
    entry: str
    expected: int = 0
    complete: int = 0
    failed: int = 0
    leaves: Counter[str] = field(default_factory=Counter)
    background: Counter[str] = field(default_factory=Counter)
    censoring: Counter[str] = field(default_factory=Counter)

    @property
    def missing(self) -> int:
        return self.expected - self.complete


def _plan(
    slots: Sequence[PlanSlot],
) -> tuple[tuple, dict[str, tuple[str | None, str, str]], str]:
    """Canonical fixed plan shape, invariant to trace-local span identifiers."""
    if not 1 <= len(slots) <= MAX_PLAN_SLOTS:
        raise ValueError("invalid fixed plan size")
    index = {}
    children = defaultdict(list)
    for sid, parent, service, operation in slots:
        if (
            not all(
                isinstance(x, str)
                and 0 < len(x) <= 512
                and x.strip() == x
                and x.isprintable()
                for x in (sid, service, operation)
            )
            or (parent is not None and (not isinstance(parent, str) or not parent))
            or sid in index
        ):
            raise ValueError("invalid fixed plan slot")
        index[sid] = (parent, service, operation)
        children[parent].append(sid)
    if len(children[None]) != 1 or any(
        parent is not None and parent not in index for parent in children
    ):
        raise ValueError("fixed plan requires one complete root")
    root = children[None][0]
    visited = set()

    def shape(sid: str, depth: int) -> tuple:
        if sid in visited or depth > 64:
            raise ValueError("cyclic or too deep fixed plan")
        visited.add(sid)
        _, service, op = index[sid]
        return (
            service,
            op,
            tuple(sorted(shape(child, depth + 1) for child in children[sid])),
        )

    signature = shape(root, 0)
    if len(visited) != len(index):
        raise ValueError("disconnected fixed plan")
    return signature, index, index[root][1]


def _window(
    rows: Iterable[SpanRow], inventory: Mapping[str, Sequence[PlanSlot]]
) -> dict[tuple, _Cohort]:
    if not 1 <= len(inventory) <= MAX_REQUESTS:
        raise ValueError("independent request inventory outside bounds")
    data = observe_spans(rows)
    if data.counts["row_budget_reached"] or any(
        data.counts[k]
        for k in ("cyclic_identities", "conflicting_identities", "invalid_rows")
    ):
        raise ValueError("malformed or incomplete span input budget")
    groups = defaultdict(dict)
    for (trace, sid), span in data.spans.items():
        if trace not in inventory:
            raise ValueError("trace outside declared inventory")
        groups[trace][sid] = span
    cohorts: dict[tuple, _Cohort] = {}
    total_slots = 0
    for trace, slots in inventory.items():
        if (
            not isinstance(trace, str)
            or not trace
            or len(trace) > 256
            or trace.strip() != trace
            or not trace.isprintable()
        ):
            raise ValueError("invalid inventory trace ID")
        total_slots += len(slots)
        if total_slots > MAX_ROWS:
            raise ValueError("inventory slot budget exceeded")
        shape, expect, root_service = _plan(slots)
        cohort = cohorts.setdefault(
            shape, _Cohort({v[1] for v in expect.values()}, root_service)
        )
        if len(cohorts) > MAX_COHORTS:
            raise ValueError("cohort budget exceeded")
        cohort.expected += 1
        observed = groups.get(trace, {})
        for sid, span in observed.items():
            if sid not in expect or (span[1], span[0], span[2]) != expect[sid]:
                raise ValueError(
                    "observed slot contradicts independently declared plan"
                )
        # Explicit outcomes are required, not merely an absence of ERROR marks.
        # Whole requests are censored if any expected slot or status is unavailable.
        if set(observed) != set(expect):
            cohort.censoring["MISSING_PLANNED_SPANS"] += 1
            continue
        if any(s[-1] is None for s in observed.values()):
            cohort.censoring["UNKNOWN_SPAN_OUTCOME"] += 1
            continue
        request = _request(observed)
        if request is None:
            cohort.censoring["INVALID_SYNCHRONOUS_TRACE"] += 1
            continue
        cohort.complete += 1
        if request.chain:
            cohort.failed += 1
            cohort.leaves.update({service for service, _ in request.leaves})
        else:
            cohort.background.update({service for service, _ in request.marked})
    return cohorts


def assess_branch_frontiers(
    before: Iterable[SpanRow],
    after: Iterable[SpanRow],
    *,
    before_inventory: Mapping[str, Sequence[PlanSlot]],
    after_inventory: Mapping[str, Sequence[PlanSlot]],
) -> dict[str, Any]:
    """Return supported *candidate endpoint changes*, never certified roots.

    Match on the independently fixed planned tree, not the failure-dependent
    retained call set. Count a request at most once per service, including
    distinct branches at different depths. Missing requests contribute worst-
    case counts, not negative evidence. An observed leaf must also exceed
    its post-window background error frequency (entry service excepted).
    Conditional tails are screening scores under independent requests; they
    are not calibrated probabilities of fault origin.
    """
    if not before_inventory.keys().isdisjoint(after_inventory):
        raise ValueError("reference and incident request inventories overlap")
    old = _window(before, before_inventory)
    new = _window(after, after_inventory)
    common = old.keys() & new.keys()
    comparisons = sum(len(new[key].services) for key in common)
    cutoff = 0.01 / max(1, 2 * comparisons)
    findings = []
    withheld: Counter[str] = Counter()
    for key in sorted(common):
        ref, inc = old[key], new[key]
        plan_digest = hashlib.sha256(
            json.dumps(key, separators=(",", ":")).encode()
        ).hexdigest()
        if not ref.complete or not inc.complete:
            withheld["NO_COMPLETE_COMPARABLE_WINDOW"] += len(inc.services)
            continue
        for service in sorted(inc.services):
            a, b = inc.leaves[service], ref.leaves[service]
            # Least-favorable contrast over unobserved complete-request outcomes.
            low = a / inc.expected - (b + ref.missing) / ref.expected
            high = (a + inc.missing) / inc.expected - b / ref.expected
            if not a:
                withheld["NO_OBSERVED_ENDPOINT"] += 1
                continue
            if low <= 0:
                withheld["WORST_CASE_CHANGE_NOT_POSITIVE"] += 1
                continue
            change_tail = upper_tail(a, b + ref.missing, inc.expected, ref.expected)
            if change_tail > cutoff:
                withheld["INSUFFICIENT_CHANGE_EVIDENCE"] += 1
                continue
            association_tail = None
            if service != inc.entry:
                clean = inc.complete - inc.failed
                if not clean:
                    withheld["NO_COMPARABLE_CLEAN_REQUESTS"] += 1
                    continue
                # Enlarge both populations pessimistically. Missing requests
                # could weaken association via either failed-negative or clean-
                # positive outcomes. The doubled worst case is conservative.
                association_tail = upper_tail(
                    a,
                    inc.background[service] + inc.missing,
                    inc.failed + inc.missing,
                    clean + inc.missing,
                )
                if association_tail > cutoff:
                    withheld["BACKGROUND_ASSOCIATION_UNRESOLVED"] += 1
                    continue
            findings.append(
                {
                    "service": service,
                    "entry": inc.entry,
                    "plan_sha256": plan_digest,
                    "before_leaf_count": b,
                    "after_leaf_count": a,
                    "before_expected": ref.expected,
                    "after_expected": inc.expected,
                    "before_censored": ref.missing,
                    "after_censored": inc.missing,
                    "increase_bounds": [low, high],
                    "change_tail": change_tail,
                    "background_tail": association_tail,
                }
            )
    candidates = sorted({row["service"] for row in findings})
    before_censoring: Counter[str] = Counter()
    after_censoring: Counter[str] = Counter()
    for cohort in old.values():
        before_censoring.update(cohort.censoring)
    for cohort in new.values():
        after_censoring.update(cohort.censoring)
    next_evidence = []
    if before_censoring:
        next_evidence.append(
            "Restore or independently account for missing reference observations."
        )
    if after_censoring:
        next_evidence.append(
            "Restore or independently account for missing incident observations."
        )
    if old.keys() != new.keys():
        next_evidence.append(
            "Acquire reference observations for the same independently declared call plan."
        )
    if (
        withheld["NO_COMPARABLE_CLEAN_REQUESTS"]
        or withheld["BACKGROUND_ASSOCIATION_UNRESOLVED"]
    ):
        next_evidence.append(
            "Obtain comparable clean requests or direct error-continuity evidence."
        )
    return {
        "status": "OBSERVED_FRONTIER_CHANGE" if candidates else "INSUFFICIENT_EVIDENCE",
        "candidate_sites": candidates,
        "findings": findings,
        "before_expected": sum(c.expected for c in old.values()),
        "after_expected": sum(c.expected for c in new.values()),
        "before_censored": sum(c.missing for c in old.values()),
        "after_censored": sum(c.missing for c in new.values()),
        "matched_cohorts": len(common),
        "unmatched_before_cohorts": len(old.keys() - common),
        "unmatched_after_cohorts": len(new.keys() - common),
        "comparisons": comparisons,
        "before_censoring_reasons": dict(sorted(before_censoring.items())),
        "after_censoring_reasons": dict(sorted(after_censoring.items())),
        "withheld_comparisons": dict(sorted(withheld.items())),
        "next_evidence": next_evidence,
        "scope": "CONDITIONAL_READ_ONLY_OBSERVED_BRANCH_FRONTIERS",
        "causal_certifications": [],
        "effects_authorized": False,
    }
