"""Qualify cost of proof-directed replay scheduling on fixed local truth tables.

Run ``python -m scripts.qualify_replay_completion_budget BASELINE``. BASELINE
is a checkout or copy of its replay_frontier.py. The 240 controlled cases are
not real production incidents. Successful or failed postconditions are
revealed to the scheduler only for its chosen distinct comparisons.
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
GOALS = ("safe_write", "availability", "latency")
SEEDS = (6128031, 4925417)


def panel(seed):
    rng = random.Random(seed)
    for i in range(120):
        family = i % 6
        names = tuple("abcdefg"[:5 + i % 3])
        width = 2 + (i // 6) % 2
        universe = [
            frozenset(selection)
            for n in range(width + 1)
            for selection in itertools.combinations(names, n)
        ]
        table = {r: tuple(rng.random() < .65 for _ in GOALS) for r in universe}
        table[EMPTY] = (False, False, True)
        observed = {EMPTY: table[EMPTY]}
        if family == 0:  # irreducible unknown singletons mixed with measured failures
            for k, name in enumerate(rng.sample(list(names), len(names))):
                r = frozenset((name,))
                table[r] = (False, True, True) if k % 2 else (False, False, False)
                observed[r] = (None, True, True) if k % 2 else table[r]
        elif family == 1:  # arbitrary partial snapshot, no unknown observations
            observed.update({r: table[r] for r in universe[1:] if rng.random() < .3})
        elif family == 2:  # arbitrary mixed snapshot, with attempted unknowns
            for r in universe[1:]:
                if rng.random() < .4:
                    if rng.random() < .6:
                        observed[r] = table[r]
                    else:
                        table[r] = (*table[r][:2], True)
                        observed[r] = (None, None, True)
        elif family == 3:  # cold start
            pass
        elif family == 4:  # all singletons already observed definitively
            observed.update({r: table[r] for r in universe[1:] if len(r) == 1})
        else:  # one unknown singleton with other nearby candidates still available
            unknown = frozenset((rng.choice(names),))
            table[unknown] = (table[unknown][0], True, table[unknown][2])
            observed[unknown] = (None, True, None)
            observed.update({
                r: table[r] for r in universe[1:] if r not in observed and rng.random() < .2
            })
        # Require every observed definite cell to agree with the full table.
        if not all(
            all(old is None or old == actual for old, actual in zip(v, table[r], strict=True))
            for r, v in observed.items()
        ):
            raise AssertionError("inconsistent controlled observations")
        truth = {r for r, v in table.items() if all(v)}
        minima = {r for r in truth if not any(q < r for q in truth)}
        yield family, names, width, table, observed, minima


def evaluate(method, seed, *, report_bounds=False):
    by = collections.defaultdict(collections.Counter)
    for family, names, width, table, start, minima in panel(seed):
        record = dict(start)
        initial_status = None
        for t in range(9):
            outcome = method(names, GOALS, record, max_width=width)
            verified = set(outcome.verified_minimal)
            possible = set(outcome.possible_minimal)
            if not verified <= minima <= possible or outcome.effects_authorized:
                raise AssertionError("unsound frontier or effect authority")
            if t == 0 and report_bounds:
                initial_status = outcome.completion_budget_status(8)
                by[family]["initial_" + initial_status] += 1
            if t == 8 or outcome.next_replay is None:
                break
            query = outcome.next_replay
            if query in record:
                raise AssertionError("comparison implicitly repeated")
            ready = all(q in record and False in record[q] for q in table if q < query)
            by[family]["nonready"] += not ready
            record[query] = table[query]
            by[family]["queries"] += 1
        complete = outcome.status != "PARTIAL"
        if initial_status in ("IMPOSSIBLE_UNRESOLVED_OBSERVATION", "INSUFFICIENT_BUDGET") and complete:
            raise AssertionError("completion contradicted exact initial lower bound")
        if initial_status in ("COMPLETE", "GUARANTEED_IF_DEFINITIVE") and not complete:
            raise AssertionError("definitive comparisons contradicted initial guarantee")
        by[family]["verified_cases"] += bool(outcome.verified_minimal)
        by[family]["verified_alternatives"] += len(outcome.verified_minimal)
        by[family]["complete"] += complete
        by[family]["remaining_possible"] += len(outcome.possible_minimal) - len(outcome.verified_minimal)
        by[family]["cases"] += 1
    return {str(k): dict(v) for k, v in by.items()}


def baseline_method(path):
    source = path / "backend/evaluation/replay_frontier.py" if path.is_dir() else path
    spec = importlib.util.spec_from_file_location("replay_completion_baseline", source)
    if spec is None or spec.loader is None:
        raise ValueError("invalid baseline snapshot")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.assess_repair_frontier


def legacy_narrowing(*args, **kwargs):
    return assess_repair_frontier(*args, **kwargs, allow_unverified_narrowing=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    baseline = baseline_method(args.baseline)
    for seed in SEEDS:
        old = evaluate(baseline, seed)
        legacy = evaluate(legacy_narrowing, seed)
        if old != legacy:
            raise AssertionError("explicit narrowing changed baseline scheduler results")
        print(json.dumps({
            "seed": seed,
            "baseline": old,
            "candidate": evaluate(assess_repair_frontier, seed, report_bounds=True),
            "explicit_narrowing_matches_baseline": True,
        }, sort_keys=True))


if __name__ == "__main__":
    main()
