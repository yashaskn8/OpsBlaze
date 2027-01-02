"""Replay fixed workloads with the same grader on the same exported observations."""

import json
from pathlib import Path

from backend.evaluation.failure_origin import collect_requests, rank_changed_origins
from scripts import omega6_cases as cases
from scripts.omega4_score import digest
from scripts.omega5_score import baselines, sources
from scripts.omega5_workload import capture

LAB = Path(".venv/o6")


def scoring(windows, fixed=False):
    old, new = map(collect_requests, windows)
    if any(
        len(requests) != len({r[0] for r in rows})
        for rows, requests in zip(windows, (old, new), strict=True)
    ):
        raise ValueError("missing request")
    return (
        rank_changed_origins(old, new, separate_background=True, fixed_paths=fixed),
        baselines(old, new)["leaf_change"],
    )


def structural(windows):
    return digest([[(*r[:5], r[7]) for r in window] for window in windows])


def baseline():
    structure, forecasts, full = [], [], []
    with capture() as collector:
        for index, group in enumerate(cases.FAULTS + cases.CONTROLS):
            for i in range(cases.REPEATS):
                seed = cases.SEED + index * cases.REPEATS + i
                windows, _ = cases.trial(collector, group, seed)
                structure.append(structural(windows))
                forecasts.append(digest(scoring(windows, True)))
                full.append(digest(windows))
            print(group, flush=True)
    return {
        "structure": digest(structure),
        "forecasts": digest(forecasts),
        "raw": digest(full),
    }


if __name__ == "__main__":
    LAB.mkdir(exist_ok=True, parents=True)
    result = baseline()
    result["sources"] = sources(__file__, cases.__file__)
    (LAB / "baseline.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result)
