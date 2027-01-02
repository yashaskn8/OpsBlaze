"""Owner-controlled, pure library parsing with exact input substitution."""

import argparse
import json
import random
import tomllib
import xml.etree.ElementTree as xml
from collections import Counter
from itertools import combinations
from pathlib import Path

from backend.evaluation.replay_explanations import minimal_repairs
from backend.evaluation.replay_frontier import assess_repair_frontier

LIBRARIES = ("json", "toml", "xml")
GROUPS = (
    "shared",
    "independent",
    "mixed",
    "three",
    "alternatives",
    "two_paths",
    "nonmonotonic",
    "audit",
)
SEMANTIC = ("shared", "a", "b", "backup", "override", "guard", "audit", "spare")


def decoder(family):
    return {
        "json": (json.loads, "[]", "["),
        "toml": (tomllib.loads, "n=1", "n="),
        "xml": (xml.fromstring, "<n/>", "<n>"),
    }[family]


def evaluate(family, mode, broken, changed):
    parser, good, bad = decoder(family)
    # All reads are explicitly exercised, even if the enclosing computation
    # could short-circuit. Each boolean is based on an actual library call.
    result = {}
    for name in SEMANTIC:
        payload = bad if name in broken and name not in changed else good
        try:
            parser(payload)
            result[name] = True
        except (ValueError, xml.ParseError):
            result[name] = False
    shared = result["shared"]
    a = result["a"]
    b = result["b"]
    if mode == "alternatives":
        a = a or result["backup"]
    if mode == "two_paths":
        return (
            result["override"] or (shared and a),
            result["override"] or (shared and b),
        )
    if mode == "nonmonotonic":
        # Restoring the guard itself disables the alternative branch; a
        # successful subset does not imply successful supersets.
        a = a and not result["guard"]
    return (shared and a, shared and b)


def cases():
    for i, group in enumerate(GROUPS):
        for family in LIBRARIES:
            for rep in range(3):
                rng = random.Random(849231 + i * 9 + rep)
                names = tuple(rng.sample(tuple("ABCDEFGH"), 8))
                mapping = dict(zip(SEMANTIC, names, strict=True))
                broken, expected = {
                    "shared": ({"shared"}, [{"shared"}]),
                    "independent": ({"a", "b"}, [{"a", "b"}]),
                    "mixed": ({"shared", "a"}, [{"shared", "a"}]),
                    "three": ({"shared", "a", "b"}, [{"shared", "a", "b"}]),
                    "alternatives": (
                        {"a", "b", "backup"},
                        [{"a", "b"}, {"backup", "b"}],
                    ),
                    "two_paths": ({"a", "b", "override"}, [{"override"}, {"a", "b"}]),
                    "nonmonotonic": ({"a", "guard"}, [{"a"}]),
                    "audit": ({"b", "audit"}, [{"b"}]),
                }[group]
                # The same unrelated corrupt audit field can be present in any case.
                if rng.random() < 0.5:
                    broken = broken | {"audit"}
                truth = {frozenset(mapping[n] for n in p) for p in expected}
                yield group, family, rep, names, mapping, broken, truth


def observe(case, selection):
    mode, family, _, _, mapping, broken, _ = case
    return evaluate(
        family,
        mode,
        broken,
        {name for name, value in mapping.items() if value in selection},
    )


GOALS = ("branch_a", "branch_b")


def run_policy(case, width, *, cap=None, footprint=True):
    names = case[3]
    outcomes = {frozenset(): observe(case, frozenset())}
    while True:
        report = assess_repair_frontier(names, GOALS, outcomes, max_width=width)
        if cap is not None and len(outcomes) >= cap:
            break
        next_probe = (
            report.next_replay
            if footprint
            else next(
                (
                    repair
                    for repair in report.possible_minimal
                    if repair not in outcomes
                ),
                None,
            )
        )
        if next_probe is None:
            break
        outcomes[next_probe] = observe(case, next_probe)
    return report, outcomes


def canonical(values):
    return [
        sorted(value)
        for value in sorted(values, key=lambda v: (len(v), tuple(sorted(v))))
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error("choose a new or empty evidence directory")
    out.mkdir(parents=True, exist_ok=True)
    counts, records = Counter(), []
    for case in cases():
        group, family, rep, names, _, _, truth = case
        # Independent actual executions for the full table, then each
        # candidate policy. No hidden truth is passed to the selector.
        full = {
            frozenset(s): observe(case, frozenset(s))
            for width in range(4)
            for s in combinations(names, width)
        }
        full_bool = {p: all(v) for p, v in full.items()}
        minimal3 = {
            p
            for p, good in full_bool.items()
            if good and not any(q < p and success for q, success in full_bool.items())
        }
        minimal2 = minimal_repairs(
            names, {p: v for p, v in full_bool.items() if len(p) <= 2}
        )
        counts["cases"] += 1
        counts["exhaustive2_calls"] += sum(len(p) <= 2 for p in full)
        counts["exhaustive3_calls"] += len(full)
        counts["exhaustive2_full_truth"] += minimal2 == truth
        counts["exhaustive3_full_truth"] += minimal3 == truth
        full_reports = {}
        for width, baseline in ((2, minimal2), (3, minimal3)):
            result, observed = run_policy(case, width)
            verified = set(result.verified_minimal)
            counts[f"adaptive{width}_calls"] += len(observed)
            counts[f"adaptive{width}_matched"] += verified == baseline
            counts[f"adaptive{width}_full_truth"] += verified == truth
            counts[f"adaptive{width}_complete"] += result.status in (
                "COMPLETE",
                "NO_BOUNDED_REPAIR",
            )
            counts[f"adaptive{width}_false_verified"] += len(verified - truth)
            full_reports[str(width)] = result.to_summary()
        partial_reports = {}
        for policy, footprint in (("width_first", False), ("footprint", True)):
            result, observed = run_policy(case, 3, cap=12, footprint=footprint)
            counts[f"{policy}_budget_calls"] += len(observed)
            counts[f"{policy}_budget_verified_cases"] += bool(result.verified_minimal)
            counts[f"{policy}_budget_verified_repairs"] += len(result.verified_minimal)
            counts[f"{policy}_budget_wrong_verified"] += len(
                set(result.verified_minimal) - truth
            )
            counts[f"{policy}_budget_lost_truth"] += len(
                truth - set(result.possible_minimal)
            )
            partial_reports[policy] = result.to_summary()
        records.append(
            {
                "group": group,
                "family": family,
                "repeat": rep,
                "truth": canonical(truth),
                "complete_tables": full_reports,
                "partial_budget": partial_reports,
            }
        )
    (out / "qualification.json").write_text(
        json.dumps({"counts": dict(counts), "cases": records}, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(dict(counts), sort_keys=True))


if __name__ == "__main__":
    main()
