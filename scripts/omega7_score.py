"""Paired passive evaluation. Only the independent grader sees the repair outcomes."""

import argparse
import json
import random
import statistics
import time
from pathlib import Path

from backend.evaluation import exception_flow, local_translation
from backend.evaluation.exception_flow import Relation
from backend.evaluation.local_translation import LocalFrame, original_relation
from scripts import (
    omega6_cases,
    omega6_eval,
    omega6_transfer,
    omega7_baseline,
    omega7_cases,
)
from scripts.omega4_score import credit, digest
from scripts.omega5_workload import capture
from scripts.omega6_eval import FLOW, observe, summary
from scripts.omega6_score import structural
from scripts.omega7_baseline import DOCS, LAB, baselines, fingerprint, grade, stamp

GUARDED = FLOW | {Relation.LOCAL_IMPLICIT, Relation.LOCAL_SUPPRESSED}
POLICIES = {"guarded": GUARDED, "permissive": GUARDED | {Relation.LOCAL_PLAIN}}
ARCHIVE = DOCS.with_name("titan_omega_vi")


def generate(module, collector):
    if module is omega6_transfer:
        index = 0
        for family in module.LIBRARIES:
            for group in module.GROUPS:
                for _ in range(module.REPEATS):
                    windows, repair, _, _, truth = module.trial(
                        collector, family, group, module.SEED + index
                    )
                    index += 1
                    yield group, windows, truth, repair
        return
    for j, group in enumerate(module.FAULTS + module.CONTROLS):
        for i in range(module.N if module is omega7_cases else module.REPEATS):
            if module is omega7_cases:
                windows, truth = module.trial(collector, group, i)
            else:
                windows, truth = module.trial(
                    collector, group, module.SEED + j * module.REPEATS + i
                )
            yield group, windows, truth, None


def interval(rows, candidate, comparator):
    strata = {}
    for group, scores, _ in rows:
        strata.setdefault(group, []).append(scores[candidate] - scores[comparator])
    if "twin_parent" in strata:
        strata["twins"] = [
            a + b
            for a, b in zip(
                strata.pop("twin_parent"), strata.pop("twin_source"), strict=True
            )
        ]
    rng = random.Random(47013)
    draws = sorted(
        sum(sum(rng.choices(d, k=len(d))) for d in strata.values()) / len(rows)
        for _ in range(5000)
    )
    return draws[125], draws[4874]


def run(mode):
    module = {
        "fresh": omega7_cases,
        "previous": omega6_cases,
        "transfer": omega6_transfer,
    }[mode]
    fixed = module is omega6_cases
    start = time.process_time()
    manifest, inputs, predictions, records, identifiers, times = [], [], [], [], {}, []
    with capture() as collector, observe(module, LocalFrame) as links:
        for group, windows, truth, repair in generate(module, collector):
            if len(links) != 2:
                raise ValueError("incomplete span export")
            raw = [{k: original_relation(v) for k, v in part.items()} for part in links]
            ranks = baselines(windows, raw, fixed)
            if mode == "fresh":
                manifest.append(stamp(windows, raw, truth, ranks))
            else:
                controls = ranks if repair is None else {"repair": repair, **ranks}
                manifest.append(digest(controls))
            inputs.append(digest([windows, links]))
            identifiers.setdefault(group, []).append(
                digest([structural(windows), links])
            )
            for name, policy in POLICIES.items():
                t = time.perf_counter_ns()
                ranks[name], ranks[name + "_leaf"] = grade(
                    windows, links, policy, fixed
                )
                if name == "guarded":
                    times.append((time.perf_counter_ns() - t) / 1e6)
            links.clear()
            predictions.append(digest(ranks))
            records.append(
                (
                    group,
                    {k: credit(v, truth) for k, v in ranks.items()},
                    {k: int(bool(v)) for k, v in ranks.items()},
                )
            )
            if len(records) % 80 == 0:
                print(len(records), flush=True)
    if mode == "fresh":
        frozen = json.loads((LAB / "freeze.json").read_text())
        if [
            fingerprint(f)
            for f in (module.__file__, omega7_baseline.__file__, DOCS / "protocol.md")
        ] != [frozen["generator"], frozen["grader"], frozen["protocol"]]:
            raise ValueError("protocol drift")
        expected = frozen["manifest"]
    else:
        path = ARCHIVE / ("fresh.json" if fixed else "transfer.json")
        expected = json.loads(path.read_text())["forecasts"]
    if digest(manifest) != expected:
        raise ValueError("baseline or paired input drift")
    singles = module.SINGLE if module is omega6_transfer else module.FAULTS
    faults = [r for r in records if r[0] in singles]
    report = {
        "sources": {
            Path(f).name: fingerprint(f)
            for f in (
                __file__,
                module.__file__,
                omega6_eval.__file__,
                omega7_baseline.__file__,
                exception_flow.__file__,
                local_translation.__file__,
                DOCS / "protocol.md",
            )
        },
        "manifest": expected,
        "observations": digest(inputs),
        "predictions": digest(predictions),
        "grades": digest(records),
        "cpu_seconds": time.process_time() - start,
        "scoring_ms": [statistics.median(times), sorted(times)[int(0.95 * len(times))]],
        "faults": summary(faults),
        "controls": summary([r for r in records if r[0] in ("noise", "stable")]),
        "groups": {g: summary([r for r in records if r[0] == g]) for g in identifiers},
        "guarded_delta_95": {
            name: interval(faults, "guarded", name)
            for name in (
                "flow",
                "context",
                "context_leaf",
                "guarded_leaf",
                "permissive",
            )
        },
    }
    if mode == "fresh":
        report["identical_twin_pairs"] = sum(
            a == b
            for a, b in zip(
                identifiers["twin_source"], identifiers["twin_parent"], strict=True
            )
        )
    (LAB / (mode + "_result.json")).write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["previous", "transfer", "fresh"])
    LAB.mkdir(parents=True, exist_ok=True)
    run(parser.parse_args().mode)
