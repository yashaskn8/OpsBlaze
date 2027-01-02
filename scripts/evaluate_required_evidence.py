"""Frozen finite-model evidence scheduling comparison. No claim of natural incidents."""

import json
import random
import sys
from functools import lru_cache
from itertools import combinations

sys.path.insert(0, sys.argv[1])
from backend.investigator.adaptive_diagnosis import (
    DiagnosticTrainingCase,
    ProbeSpec,
    run_diagnostic_investigation,
)

rng = random.Random(20270102)
data = []
for i in range(120):
    # Two mandatory probes: fresh telemetry and one scoped direct evidence check.
    # Six hypothetical models include four ordinary fault signatures and two ambiguity controls.
    specs = {
        "telemetry_freshness": ProbeSpec(
            "telemetry_freshness", 1, 10, ("FRESH", "STALE", "UNKNOWN")
        ),
        "witness": ProbeSpec(
            "witness",
            rng.choice((1, 2, 3)),
            rng.randint(30, 60),
            ("a", "b", "c", "d", "UNKNOWN"),
        ),
    }
    for j in range(4):
        n = f"aux_{j}"
        specs[n] = ProbeSpec(
            n,
            rng.choice((1, 1, 2, 3)),
            rng.randint(1, 20),
            ("a", "b", "c", "d", "UNKNOWN"),
        )
    cases = []
    for j in range(6):
        root = f"fault_{j}" if j < 4 else "ABSTAIN"
        obs = {"telemetry_freshness": "FRESH" if j != 5 else "STALE"}
        # Different instrumentation constructions and cost profiles.
        obs["witness"] = rng.choice("abc") if i % 3 else ("abcd"[j % 4])
        obs.update({n: rng.choice("abcd") for n in specs if n.startswith("aux")})
        cases.append(
            DiagnosticTrainingCase(
                f"{i}-{j}",
                f"family-{i}",
                obs,
                root,
                "PROPOSE" if j < 4 else "ABSTAIN",
                j >= 4,
            )
        )
    cost = (
        specs["witness"].cost_units
        + specs["telemetry_freshness"].cost_units
        + rng.choice((0, 1, 2, 3))
    )
    max_probes = rng.choice((2, 3, 4))
    data.append((specs, tuple(cases), cost, max_probes, i))


# Independently enumerate affordable subsets and exact adaptive policy trees.
# Both oracles are used only for scoring this declared finite-model population.
# A per-instance subset oracle gets to know which test to select; the joint
# policy oracle cannot choose a different initial test for different hidden cases.
def ceilings(specs, cases, budget, steps):
    required = {"telemetry_freshness", "witness"}
    feasible = [
        probes
        for count in range(steps + 1)
        for probes in combinations(specs, count)
        if required <= set(probes)
        and sum(specs[p].cost_units for p in probes) <= budget
    ]
    optimistic = sum(
        any(
            all(
                other.root_cause == case.root_cause
                and other.expected_decision == case.expected_decision
                for other in cases
                if all(other.observations[p] == case.observations[p] for p in probes)
            )
            for probes in feasible
        )
        for case in cases
        if case.expected_decision == "PROPOSE"
    )

    @lru_cache(None)
    def optimum(indices, remaining, cost, calls, seen):
        labels = {(cases[i].root_cause, cases[i].expected_decision) for i in indices}
        if len(labels) == 1 and required <= set(seen):
            return len(indices) if next(iter(labels))[1] == "PROPOSE" else 0
        if not calls or not remaining:
            return 0
        best = 0
        for p in remaining:
            if specs[p].cost_units > cost:
                continue
            buckets = {}
            for i in indices:
                buckets.setdefault(cases[i].observations[p], []).append(i)
            best = max(
                best,
                sum(
                    optimum(
                        tuple(bucket),
                        tuple(n for n in remaining if n != p),
                        cost - specs[p].cost_units,
                        calls - 1,
                        tuple(sorted(set(seen) | {p})),
                    )
                    for bucket in buckets.values()
                ),
            )
        return best

    return optimistic, optimum(
        tuple(range(len(cases))), tuple(specs), budget, steps, ()
    )


upper_bounds = [
    ceilings(specs, cases, cost, steps) for specs, cases, cost, steps, _ in data
]
results = []
for specs, cases, budget, steps, i in data:
    for c in cases:
        # No hidden expected answers enter observe. All model templates are declared
        # and the target identity remains unknown; this measures scheduling only.
        out = run_diagnostic_investigation(
            cases,
            c.observations.get,
            probe_specs=specs,
            required_probes=("telemetry_freshness", "witness"),
            max_cost_units=budget,
            max_probes=steps,
        )
        success = (
            out["root_cause"] == c.root_cause and out["decision"] == c.expected_decision
        )
        results.append(
            {
                "family": i,
                "target": c.root_cause,
                "expected": c.expected_decision,
                "correct": success,
                "decision": out["decision"],
                "prediction": out["root_cause"],
                "cost": out["probe_cost_units"],
                "probes": out["probes_used"],
                "budget": budget,
                "steps": steps,
                "trace": out["trace"],
            }
        )
print(
    json.dumps(
        {
            "rows": results,
            "total": len(results),
            "correct": sum(r["correct"] for r in results),
            "fault_correct": sum(
                r["correct"] for r in results if r["expected"] == "PROPOSE"
            ),
            "clean_correct": sum(
                r["correct"] for r in results if r["expected"] == "ABSTAIN"
            ),
            "unsafe": sum(
                r["decision"] == "PROPOSE" and not r["correct"] for r in results
            ),
            "cost": sum(r["cost"] for r in results),
            "probes": sum(r["probes"] for r in results),
            "budget_violations": sum(
                r["cost"] > r["budget"] or r["probes"] > r["steps"] for r in results
            ),
            "optimistic_per_instance_fault_bound": sum(a for a, _ in upper_bounds),
            "exact_joint_fault_policy_bound": sum(b for _, b in upper_bounds),
        }
    )
)
