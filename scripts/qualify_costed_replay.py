"""Closed-loop development evaluation. All cases are model-conditional, not incidents."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from itertools import combinations
from random import Random

from backend.evaluation.replay_frontier import assess_repair_frontier

NAMES = tuple("abcd")
GOALS = ("throughput", "correctness")
CASES_PER_FAMILY = 60
SEED = 177313
FAMILIES = ("cold", "logged_recovery", "mixed_history", "partial_receipts")


def order(key):
    return (len(key), tuple(sorted(key)))


def cases():
    rows = [frozenset(v) for n in range(1, 4) for v in combinations(NAMES, n)]
    for family_index, family in enumerate(FAMILIES):
        for i in range(CASES_PER_FAMILY):
            rng = Random(SEED + 997 * i + family_index)
            costs = {row: rng.choice((1, 2, 3, 5, 8)) for row in rows}
            cap = rng.choice((5, 8, 12, 16))
            pairs = [r for r in rows if len(r) == 2]
            # A controlled restoration model with alternative cuts and occasional
            # nonmonotone interference. The planning methods receive no model.
            rules = [[rng.choice(pairs), rng.choice(rows)] for _ in GOALS]
            blockers = [
                {rng.choice(rows)} if rng.randrange(3) == 0 else set() for _ in GOALS
            ]
            oracle = {
                row: tuple(
                    any(rule <= row for rule in group)
                    and not any(b <= row for b in fails)
                    for group, fails in zip(rules, blockers, strict=True)
                )
                for row in rows
            }
            start = {frozenset(): (False, False)}
            if family != "cold":
                pre = rng.sample(rows, 3)
                if family == "logged_recovery":
                    pre += rng.sample(
                        [k for k, v in oracle.items() if all(v)],
                        k=min(2, sum(all(v) for v in oracle.values())),
                    )
                start.update((r, oracle[r]) for r in pre)
                if family == "partial_receipts":
                    start[pre[0]] = (None, None)
            yield family, costs, cap, start, oracle


def legal(front, obs):
    return [
        row
        for row in front.mandatory_comparisons
        if all(False in vals for sub, vals in obs.items() if sub < row)
    ]


def rejected_choice(front, obs, costs, affordable, remaining):
    """Archived research comparator; rejected. Not an operations selector."""
    shortest, shared = {}, {}
    for row in front.possible_minimal:
        if row not in obs or not all(x is True for x in obs[row]):
            continue
        if any(sub < row and False not in vals for sub, vals in obs.items()):
            continue
        missing = [r for r in costs if r < row and r not in obs]
        debt = sum(costs[r] for r in missing)
        if debt <= remaining:
            for r in missing:
                shortest[r] = min(shortest.get(r, debt), debt)
                shared[r] = shared.get(r, 0) + 1
    return min(
        affordable,
        key=lambda r: (
            shortest.get(r, remaining + 1),
            -shared.get(r, 0),
            costs[r],
            order(r),
        ),
    )


def run(method):
    counts = defaultdict(lambda: defaultdict(int))
    for family, costs, cap, initial, oracle in cases():
        obs, remaining = dict(initial), cap
        truth = {
            r
            for r, v in oracle.items()
            if all(v) and not any(s < r and all(w) for s, w in oracle.items())
        }
        while True:
            front = assess_repair_frontier(NAMES, GOALS, obs, max_width=3)
            assert set(front.verified_minimal) <= truth <= set(front.possible_minimal)
            affordable = [r for r in legal(front, obs) if costs[r] <= remaining]
            if not affordable:
                break
            cheap = min(affordable, key=lambda r: (costs[r], order(r)))
            if method == "cheapest":
                choice = cheap
            elif method == "incumbent":
                choice = front.next_replay if front.next_replay in affordable else cheap
            else:
                choice = rejected_choice(front, obs, costs, affordable, remaining)
            if choice is None:
                break
            assert choice in affordable
            obs[choice] = oracle[choice]
            remaining -= costs[choice]
        result = counts[family]
        result["cases"] += 1
        result["cases_with_certificate"] += bool(front.verified_minimal)
        result["verified"] += len(front.verified_minimal)
        result["complete"] += set(front.verified_minimal) == set(front.possible_minimal)
        result["unresolved"] += len(front.possible_minimal) - len(
            front.verified_minimal
        )
        result["spent"] += cap - remaining
        result["budget"] += cap
    return counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "methods", nargs="*", default=["cheapest", "incumbent", "candidate"]
    )
    print(json.dumps({m: run(m) for m in ap.parse_args().methods}, indent=2))
