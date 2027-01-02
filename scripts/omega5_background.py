"""New, construction-disjoint comparison with chronic user-visible failures."""

import argparse
import json
import random
import statistics
import time
from xml.etree.ElementTree import ParseError

from backend import telemetry
from backend.evaluation.failure_origin import (
    collect_requests,
    rank_changed_origins,
    rank_origins,
)
from scripts.omega4_score import credit, digest
from scripts.omega5_score import LAB, METHODS, _summary, baselines, sources
from scripts.omega5_workload import _parse, _rows, capture

GROUPS = ("independent", "common", "censored", "weak", "stable", "caught_shift")
SEED = 14502701
REPEATS = 48


def workload(collector, group, seed):
    rng = random.Random(seed)
    names = sorted(telemetry.OPERATIONS)
    rng.shuffle(names)
    depth = rng.randint(3, 6)
    primary, chronic = rng.sample(range(depth), 2)
    incident = group not in ("stable", "caught_shift")
    background_rate = rng.uniform(0.09, 0.22)
    new_rate = rng.uniform(0.13, 0.25) if group == "weak" else rng.uniform(0.42, 0.65)
    failures = 0
    windows = []

    def call(i, defect, rescue_rate):
        with telemetry.trace_operation(names[i]):
            try:
                if i + 1 < depth:
                    call(i + 1, defect, rescue_rate)
                _parse(i % 3, i == defect)
            finally:
                if i in (0, 1):
                    try:
                        with telemetry.trace_operation(names[-1 - i]):
                            _parse(0, rng.random() < rescue_rate)
                    except ValueError:
                        # A handled failure in the cleanup path can occur
                        # after the primary one, including on healthy traffic.
                        pass

    for changed in (False, True):
        for _ in range(96):
            old = rng.random() < background_rate
            new = changed and incident and not old and rng.random() < new_rate
            if group == "replacement" and changed:
                new, old = old, False
            defect = chronic if old else primary if new else None
            rescued = changed and group not in ("stable", "independent")
            try:
                call(0, defect, 0.8 if rescued else 0.12)
            except (ValueError, ParseError):
                if defect is None:
                    raise
                failures += int(new)
        windows.append(
            _rows(collector, rng, "post" if changed else "pre", group == "censored")
        )
    if incident != bool(failures):
        raise ValueError("unexercised intervention")
    return windows, names[primary] if incident else None, failures


def fixed_workload(collector, group, seed):
    """Two predetermined request plans sharing a worker and a recovery step."""
    rng = random.Random(seed)
    names = sorted(telemetry.OPERATIONS)
    rng.shuffle(names)
    entry, high, low, worker, cleanup = names[:5]
    target = {"worse": high, "minority": low, "shared": worker, "coupled": worker}.get(
        group
    )
    chronic = rng.uniform(0.35, 0.5)
    fraction = rng.uniform(0.15, 0.25)
    failures = 0
    windows = []
    for changed in (False, True):
        rate = 1 - fraction if changed and group != "stable" else fraction
        for _ in range(192):
            driver = high if rng.random() < rate else low
            old = driver == high and rng.random() < chronic
            new = (
                changed
                and target in (worker, driver)
                and not old
                and rng.random() < 0.67
            )
            # A caught cleanup error can either drift independently or
            # coincide exactly with an unrelated user-visible fault.
            noise = (
                new
                if group == "coupled"
                else rng.random() < (0.65 if changed else 0.08)
            )
            try:
                with (
                    telemetry.trace_operation(entry),
                    telemetry.trace_operation(driver),
                ):
                    with telemetry.trace_operation(worker):
                        try:
                            int("?" if new and target == worker else "7")
                        finally:
                            try:
                                with telemetry.trace_operation(cleanup):
                                    int("?" if noise else "7")
                            except ValueError:
                                pass
                    int("?" if old or new else "7")
            except ValueError:
                if not (new or old):
                    raise
                failures += int(new)
        windows.append(_rows(collector, rng, "post" if changed else "pre", False))
    if bool(failures) != (target is not None):
        raise ValueError("unexercised intervention")
    return windows, target, failures


def main(endpoint=False, separate=False, paths=False):
    groups = (
        ("independent", "replacement", "censored", "weak", "stable", "caught_shift")
        if endpoint or separate
        else GROUPS
    )
    generate = workload
    if paths:
        groups = ("shared", "worse", "minority", "coupled", "stable", "mix")
        seed, candidate_key, comparisons = (
            61208777,
            "paths",
            (*METHODS, "endpoint", "separate"),
        )
        generate = fixed_workload
    elif separate:
        seed, candidate_key, comparisons = 50721300, "separate", (*METHODS, "endpoint")
    elif endpoint:
        seed, candidate_key, comparisons = 32951000, "endpoint", METHODS
    else:
        seed, candidate_key, comparisons = SEED, "origin", METHODS[:-1]
    rows, inputs, outputs, timings = [], [], [], []
    start = time.process_time()
    with capture() as collector:
        for j, group in enumerate(groups):
            for i in range(REPEATS):
                windows, truth, failures = generate(
                    collector, group, seed + j * REPEATS + i
                )
                inputs.append(digest(windows))
                then = time.perf_counter_ns()
                before, after = map(collect_requests, windows)
                candidate = (
                    rank_changed_origins(
                        before,
                        after,
                        separate_background=separate or paths,
                        fixed_paths=paths,
                    )
                    if endpoint or separate or paths
                    else rank_origins(before, after)
                )
                timings.append((time.perf_counter_ns() - then) / 1e6)
                ranks = {**baselines(before, after), candidate_key: candidate}
                if endpoint or separate or paths:
                    ranks["origin"] = rank_origins(before, after)
                if separate or paths:
                    ranks["endpoint"] = rank_changed_origins(before, after)
                if paths:
                    ranks["separate"] = rank_changed_origins(
                        before, after, separate_background=True
                    )
                excluded = (
                    sum(len({row[0] for row in window}) for window in windows)
                    - len(before)
                    - len(after)
                )
                if excluded < 0:
                    raise ValueError("request accounting mismatch")
                outputs.append(digest(ranks))
                rows.append(
                    {
                        "group": group,
                        "control": truth is None,
                        "excluded": excluded,
                        "exceptions": failures,
                        "made": {k: int(bool(v)) for k, v in ranks.items()},
                        **{k: credit(v, truth) for k, v in ranks.items()},
                    }
                )
            print(group, _summary(rows[-REPEATS:]), flush=True)
    faults = [r for r in rows if not r["control"]]
    rng = random.Random(1329)
    paired = {}
    for method in comparisons:
        delta = [
            [r[candidate_key] - r[method] for r in faults if r["group"] == g]
            for g in groups[:4]
        ]
        samples = sorted(
            sum(sum(rng.choices(d, k=len(d))) for d in delta) / len(faults)
            for _ in range(5000)
        )
        paired[method] = [samples[125], samples[4874]]
    result = {
        "sources": sources(__file__),
        "inputs": digest(inputs),
        "predictions": digest(outputs),
        "grades": digest(rows),
        "faults": _summary(faults),
        "paired_95": paired,
        "controls": _summary([r for r in rows if r["control"]]),
        "by_group": {g: _summary([r for r in rows if r["group"] == g]) for g in groups},
        "median_ms": statistics.median(timings),
        "p95_ms": sorted(timings)[int(0.95 * len(rows))],
        "cpu_s": time.process_time() - start,
    }
    LAB.mkdir(exist_ok=True, parents=True)
    label = "background" if candidate_key == "origin" else candidate_key
    (LAB / f"{label}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["faults"], result["controls"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--endpoint", action="store_true")
    mode.add_argument("--separate", action="store_true")
    mode.add_argument("--paths", action="store_true")
    main(**vars(parser.parse_args()))
