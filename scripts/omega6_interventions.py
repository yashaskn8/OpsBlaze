"""Local deterministic replay only. Verify the full set of minimal substitutions."""

import json
import random
import time
from contextlib import nullcontext
from itertools import combinations

from backend.evaluation.replay_explanations import minimal_repairs
from scripts.omega4_score import digest
from scripts.omega5_score import sources
from scripts.omega6_score import LAB
from scripts.omega6_transfer import FORMAT_ERRORS, LIBRARIES, decoder

SEED = 74025612
GROUPS = ("single", "joint", "alternatives", "mixed", "three")


def observe(read, data, fallback):
    def accept(value):
        try:
            read(value)
        except FORMAT_ERRORS:
            return False
        return True

    primary, backup, check, audit = data
    # Independently malformed audit data is always caught.
    accept(audit)
    if fallback:
        return accept(primary) or (accept(backup) and accept(check))
    return accept(primary) and accept(backup) and accept(check)


def challenge(group, family, rng):
    names = tuple(rng.sample(("a", "b", "c", "d"), 4))
    a, b, c, _ = names
    read, valid, invalid = decoder(family, nullcontext)
    # Expected repairs derive from the required paths, before observation.
    faults, expected = {
        "single": ((a,), [(a,)]),
        "joint": ((a, c), [(a, c)]),
        "alternatives": ((a, b), [(a,), (b,)]),
        "mixed": ((a, b, c), [(a,), (b, c)]),
        "three": ((a, b, c), []),
    }[group]
    disrupted = set(faults)
    if rng.random() < 0.8:
        disrupted.add(names[3])
    fallback = group in ("alternatives", "mixed")
    outcomes = {}
    for width in (0, 1, 2):
        for changed in combinations(sorted(names), width):
            data = tuple(
                invalid if n in disrupted and n not in changed else valid for n in names
            )
            outcomes[frozenset(changed)] = observe(read, data, fallback)
    return outcomes, {frozenset(p) for p in expected}


def canonical(sets):
    return sorted(sorted(s) for s in sets)


def main():
    counts, records = {}, []
    roster = tuple("abcd")
    start = time.process_time()
    for i, group in enumerate(GROUPS):
        row = {"n": 0, "singleton_only": 0, "full_set": 0, "exhaustive": 0}
        for j, family in enumerate(LIBRARIES):
            for k in range(12):
                rng = random.Random(SEED + i * 36 + j * 12 + k)
                outcomes, expected = challenge(group, family, rng)
                minimal = minimal_repairs(roster, outcomes)
                successes = {s for s, good in outcomes.items() if good}
                exhaustive = {s for s in successes if not any(t < s for t in successes)}
                singles = {s for s in successes if len(s) == 1}
                row["n"] += 1
                row["singleton_only"] += singles == expected
                row["full_set"] += minimal == expected
                row["exhaustive"] += exhaustive == expected
                records.append(
                    [canonical(successes), canonical(expected), canonical(minimal)]
                )
        counts[group] = row
    report = {
        "sources": sources(
            __file__,
            "scripts/omega6_transfer.py",
            "backend/evaluation/replay_explanations.py",
        ),
        "seed": SEED,
        "grades": digest(records),
        "groups": counts,
        "invocations": len(records) * 11,
        "cpu_s": time.process_time() - start,
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "interventions.json").write_text(json.dumps(report, indent=2) + "\n")
    print(counts)


if __name__ == "__main__":
    main()
