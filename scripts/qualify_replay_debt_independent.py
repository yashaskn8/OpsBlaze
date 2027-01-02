"""Independent controlled qualification of replay certificate-debt scheduling.

Run from the repository root with an exact frozen parent source:
    git show 7e545037365167c45e66861a3777fe80080a5f03:backend/evaluation/replay_frontier.py > baseline.py
    python -m scripts.qualify_replay_debt_independent baseline.py --output receipt.json

This panel is now disclosed and is diagnostic only for subsequent revisions.
It tests arbitrary nonmonotone matched truth tables, not real incidents.
"""

import argparse
import hashlib
import importlib.util
import json
import random
import sys
from itertools import combinations
from pathlib import Path

from backend.evaluation.replay_frontier import assess_repair_frontier as new

FROZEN_PANEL_SHA = "3a24ae7bc6dfcd533491bb509f58068bf98e0afed34b54b6f343b4663a395f95"
FROZEN_PARENT_SHA = "0e7387e95bb09d753482109fc3708581bb6934b9c5de6942f698ba2f534aaf92"


def panel():
    r = random.Random(7341729921)
    cases = []
    for mode in ["cold", "sparse_warm", "overlapping_warm", "unknown_guard"]:
        for j in range(60):
            n = r.randint(4, 9)
            names = tuple(f"part-{i:02d}" for i in range(n))
            width = r.choice([2, 3])
            obligations = (
                "availability",
                "transaction_integrity",
                "unchanged_invariant",
            )
            universe = [
                tuple(comb) for s in range(width + 1) for comb in combinations(names, s)
            ]
            probs = [0.13, 0.22, 0.32]
            truths = {(): [False, False, True]}
            for row in universe[1:]:
                if r.random() < probs[len(row) - 1]:
                    truths[row] = [True, True, True]
                else:
                    z = [r.random() < 0.4, r.random() < 0.4, r.random() < 0.8]
                    if all(z):
                        z[r.randrange(3)] = False
                    truths[row] = z
            observations = {(): truths[()]}
            possible_knowns = [s for s in universe[1:] if len(s) > 1 and all(truths[s])]
            if mode != "cold":
                if possible_knowns:
                    if mode == "overlapping_warm":
                        first = r.choice(possible_knowns)
                        overlap = [
                            s
                            for s in possible_knowns
                            if s != first and set(first) & set(s)
                        ]
                        knowns = [first] + r.sample(
                            overlap, k=min(len(overlap), r.randint(1, 3))
                        )
                    else:
                        knowns = [r.choice(possible_knowns)]
                    observations.update({s: truths[s] for s in knowns})
                other_candidates = [u for u in universe[1:] if u not in observations]
                prior_count = r.randint(1, min(len(other_candidates), max(1, n // 2)))
                for selected in r.sample(other_candidates, prior_count):
                    observations[selected] = truths[selected]
                if mode == "unknown_guard" and possible_knowns:
                    # An attempted incomplete subset may block an otherwise successful proof.
                    chosen = [s for s in possible_knowns if s in observations]
                    smallers = [
                        s for s in universe[1:] if any(set(s) < set(t) for t in chosen)
                    ]
                    if smallers:
                        selected = r.choice(smallers)
                        observations[selected] = [
                            v if not v and r.random() < 0.4 else None
                            for v in truths[selected]
                        ]
            cases.append(
                {
                    "mode": mode,
                    "id": f"{mode}-{j:02d}",
                    "names": names,
                    "obligations": obligations,
                    "width": width,
                    "truth": [[s, v] for s, v in truths.items()],
                    "observed": [[s, v] for s, v in observations.items()],
                }
            )
    return cases


def qualify(old, cases):
    rows = []
    for c in cases:
        table = {frozenset(s): tuple(v) for s, v in c["truth"]}
        successes = {s for s, v in table.items() if all(v)}
        truth = {s for s in successes if not any(t < s for t in successes)}
        initial = {frozenset(s): tuple(v) for s, v in c["observed"]}
        row = {"id": c["id"], "mode": c["mode"], "minimal_truth_count": len(truth)}
        for team, impl in [("baseline", old), ("candidate", new)]:
            observations = initial.copy()
            checkpoints = {}
            for step in range(7):
                out = impl(
                    tuple(c["names"]),
                    tuple(c["obligations"]),
                    observations,
                    max_width=c["width"],
                )
                v, p = set(out.verified_minimal), set(out.possible_minimal)
                assert v <= truth <= p, (c["id"], team, step, v - truth, truth - p)
                assert (
                    not out.effects_authorized
                    and not out.to_summary()["causal_certifications"]
                )
                assert out.next_replay is None or out.next_replay not in observations
                if step in (0, 2, 4, 6):
                    checkpoints[str(step)] = {
                        "complete": p == v,
                        "verified_any": bool(v),
                        "verified": len(v),
                        "possible": len(p),
                        "new_cert": max(
                            0,
                            len(v)
                            - len(
                                set(
                                    impl(
                                        tuple(c["names"]),
                                        tuple(c["obligations"]),
                                        initial,
                                        max_width=c["width"],
                                    ).verified_minimal
                                )
                            ),
                        ),
                        "cost": len(observations) - len(initial),
                    }
                if step < 6 and out.next_replay is not None:
                    observations[out.next_replay] = table[out.next_replay]
            row[team] = checkpoints
        rows.append(row)
    return rows


def show(rows):
    for mode in [None, *sorted({row["mode"] for row in rows})]:
        group = [r for r in rows if mode is None or r["mode"] == mode]
        for budget in ("0", "2", "4", "6"):
            info = {}
            for m in ("baseline", "candidate"):
                info[m] = {
                    met: sum(r[m][budget][met] for r in group)
                    for met in group[0][m][budget]
                }
            print(mode, budget, len(group), json.dumps(info))
    print(
        "zero false verified, lost true possible, duplicate retries, or authorized effects across 3360 assessments"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if hashlib.sha256(args.baseline.read_bytes()).hexdigest() != FROZEN_PARENT_SHA:
        raise ValueError("baseline does not match the frozen source identity")
    spec = importlib.util.spec_from_file_location("w6_baseline_frontier", args.baseline)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    cases = panel()
    packed = json.dumps(cases, sort_keys=True, separators=(",", ":")) + "\n"
    if hashlib.sha256(packed.encode()).hexdigest() != FROZEN_PANEL_SHA:
        raise ValueError("frozen independent panel does not reproduce")
    rows = qualify(module.assess_repair_frontier, cases)
    show(rows)
    if args.output:
        args.output.write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
