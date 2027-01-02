"""Matched local qualification of the replay frontier's evidence-debt scheduling.

Run from repository root::

    python -m scripts.qualify_replay_certificate_debt /path/to/baseline/checkout

The baseline argument can also be a copy of its replay_frontier.py. Tables
are controlled, fully specified counterfactual observations, not physical
incidents. Each arm receives the same initial partial measurements and four
additional queries; only responses to chosen queries are then revealed.
"""

import argparse
import collections
import importlib.util
import itertools
import json
import random
import sys
from pathlib import Path

from backend.evaluation.replay_frontier import assess_repair_frontier

EMPTY = frozenset()
NAMES = tuple("abcdefgh")
GOALS = ("availability", "transaction_integrity", "latency")
UNIVERSE = tuple(
    frozenset(selection)
    for width in range(4)
    for selection in itertools.combinations(NAMES, width)
)
SEEDS = (892034, 319582)


def panel(seed):
    """Freeze complete outcomes independently of either scheduling method."""
    rng = random.Random(seed)
    for i in range(96):
        family = i % 4
        names = tuple(rng.sample(list(NAMES), len(NAMES)))
        # Independent Boolean postconditions permit nonmonotonic interactions.
        table = {repair: tuple(rng.random() < .2 for _ in GOALS) for repair in UNIVERSE}
        table[EMPTY] = (False, False, False)
        _a, _b, _c, _d, e, f, g, h = names
        repair = frozenset((f, g, h)) if family in (1, 2) else frozenset((g, h))
        table[repair] = (True, True, True)
        for subset in UNIVERSE:
            if subset < repair:
                table[subset] = (False, True, False)
        if family == 0:  # a measured successful pair has one unattempted singleton
            known = frozenset((g,))
            start = {EMPTY: table[EMPTY], repair: table[repair], known: table[known]}
        elif family == 1:  # a measured triple is missing two proper pairs
            start = {
                u: table[u]
                for u in UNIVERSE
                if u <= repair and (len(u) != 2 or u == frozenset((f, g)))
            }
        elif family == 2:  # two measured successes share an unresolved subset
            other = frozenset((e, g, h))
            table[other] = (True, True, True)
            for subset in UNIVERSE:
                if subset < other:
                    table[subset] = (False, True, False)
            start = {
                u: table[u]
                for u in UNIVERSE
                if (u <= repair or u <= other)
                and (len(u) != 2 or u != frozenset((g, h)))
            }
        else:  # negative control: initial failure only, no evidence debt
            start = {EMPTY: table[EMPTY]}
            table[frozenset((g,))] = (True, False, False)
            table[frozenset((h,))] = (False, True, True)
        yield family, names, table, start


def oracle(table):
    success = {repair for repair, value in table.items() if all(value)}
    return {repair for repair in success if not any(subset < repair for subset in success)}


def evaluate(method, seed):
    by = collections.defaultdict(collections.Counter)
    for family, names, table, start in panel(seed):
        partial = dict(start)
        expected = oracle(table)
        for t in range(5):
            report = method(names, GOALS, partial, max_width=3)
            verified = set(report.verified_minimal)
            possible = set(report.possible_minimal)
            if not verified <= expected <= possible or report.effects_authorized:
                raise AssertionError("unsupported verified/possible repair or effect authority")
            if t in (1, 2, 4):
                by[family][f"cases_verified_after_{t}"] += bool(verified)
                if t != 1:
                    by[family][f"certificates_after_{t}"] += len(verified)
            if t == 4 or report.next_replay is None:
                break
            if report.next_replay in partial:
                raise AssertionError("implicit repeated comparison")
            partial[report.next_replay] = table[report.next_replay]
            by[family]["probes"] += 1
        by[family]["cases"] += 1
    return {str(family): dict(counters) for family, counters in by.items()}


def baseline_method(path):
    source = path / "backend/evaluation/replay_frontier.py" if path.is_dir() else path
    spec = importlib.util.spec_from_file_location("replay_frontier_baseline", source)
    if spec is None or spec.loader is None:
        raise ValueError("invalid baseline snapshot")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.assess_repair_frontier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    baseline = baseline_method(args.baseline)
    for seed in SEEDS:
        print(json.dumps({
            "seed": seed,
            "baseline": evaluate(baseline, seed),
            "candidate": evaluate(assess_repair_frontier, seed),
        }, sort_keys=True))


if __name__ == "__main__":
    main()
