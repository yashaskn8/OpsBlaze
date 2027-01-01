"""Same authored covariance panels as earlier negative subdivision control."""

import json
from fractions import Fraction as F
from pathlib import Path
from time import process_time

from scripts.genesis31_covariance_eval import problem

from scripts.genesis31_coefficient_family import identify, regression_only


def main():
    results = {}
    for kind in ("sparse", "stable", "scaled"):
        methods = {"regression": regression_only, "all_markov": identify}
        cells = {
            name: {
                "panels": 0,
                "coordinates": 0,
                "correct": 0,
                "wrong": 0,
                "complete": 0,
                "graph": 0,
                "exclusions": 0,
                "orthants_examined": 0,
                "cpu": 0.0,
            }
            for name in methods
        }
        for i in range(8):
            p, true, expected, _ = problem(i, kind)
            for name, fn in methods.items():
                start = process_time()
                res = fn(
                    *p,
                    complete=True,
                    causal_sufficiency=True,
                    stable_mechanism=True,
                    margin=F(1, 10),
                )
                cell = cells[name]
                cell["cpu"] += process_time() - start
                cell["panels"] += 1
                cell["coordinates"] += len(expected)
                cell["correct"] += sum(
                    a == b for a, b in zip(res.statuses, expected, strict=True)
                )
                cell["wrong"] += sum(
                    a != b and a != "undetermined"
                    for a, b in zip(res.statuses, expected, strict=True)
                )
                cell["complete"] += int(res.statuses == expected)
                cell["graph"] += int(res.feasible_graphs == (true,))
                cell["exclusions"] += int(true not in res.feasible_graphs)
                cell["orthants_examined"] += res.boxes_examined
        results[kind] = cells
    Path(
        "docs/engineering/genesis_xxxi/coefficient_family_development.json"
    ).write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
