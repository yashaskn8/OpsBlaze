"""Local synchronous-only comparison. Patch the observer solely inside this benchmark process."""

import argparse
import hashlib
import json
import random
import statistics
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from backend import telemetry
from backend.evaluation.exception_flow import ExceptionFrame, Relation
from scripts import omega5_background, omega5_pending
from scripts import omega6_cases as cases
from scripts.omega4_score import credit, digest
from scripts.omega5_score import sources
from scripts.omega5_workload import _rows, capture
from scripts.omega6_score import LAB, scoring, structural

STRICT = {Relation.SAME, Relation.EXPLICIT}
FLOW = STRICT | {Relation.SUPPRESSED}
ARMS = {"strict": STRICT, "context": FLOW | {Relation.AMBIENT}, "flow": FLOW}


@contextmanager
def observe(module, frame_type=ExceptionFrame):
    original = telemetry.trace_operation
    stack, relations, evidence = [], {}, []

    @contextmanager
    def scoped(*args, **kwargs):
        with original(*args, **kwargs) as span:
            key = span.get_span_context().span_id
            scope = stack[-1].watch(key) if stack else frame_type.root()
            try:
                with scope as frame:
                    stack.append(frame)
                    try:
                        yield span
                    finally:
                        stack.pop()
            finally:
                for child_id, relation in frame.relations.items():
                    relations[key, child_id] = relation

    def collect(collector, rng, prefix, drop):
        if stack or drop:
            raise ValueError("requires complete, closed local requests")
        spans = collector.get_finished_spans()
        links = {}
        for i, span in enumerate(spans):
            if span.parent is None or span.status.status_code.name != "ERROR":
                continue
            link = relations.get((span.parent.span_id, span.context.span_id))
            if link is not None:
                links[str(i)] = link
        relations.clear()
        evidence.append(links)
        return _rows(collector, rng, prefix, drop)

    with (
        patch.object(telemetry, "trace_operation", scoped),
        patch.object(module, "_rows", collect),
    ):
        yield evidence


def project(rows, links, allowed):
    # Unmarked parents may have unrelated recovered failures. Only gate
    # links between two marked spans, leaving raw evidence unchanged.
    failed = {r[1] for r in rows if r[7] == "ERROR"}
    projected = []
    for r in rows:
        if r[1] in failed and r[2] in failed:
            if links.get(r[1]) in (None, Relation.UNKNOWN):
                raise ValueError("missing or ambiguous observation")
            if links[r[1]] not in allowed:
                r = (*r[:7], "UNSET")
        projected.append(r)
    return projected


def population(mode):
    if mode == "paths":
        return (
            omega5_background,
            ("shared", "worse", "minority", "coupled", "stable", "mix"),
            61208777,
            48,
        )
    if mode == "pair":
        return (
            omega5_pending,
            (*omega5_pending.GROUPS, "wrapped", "opaque"),
            92347811,
            48,
        )
    return cases, cases.FAULTS + cases.CONTROLS, cases.SEED, cases.REPEATS


def summary(rows):
    return {
        "n": len(rows),
        **{
            name: {
                "hits": sum(row[1][name] for row in rows),
                "decisions": sum(row[2][name] for row in rows),
            }
            for name in rows[0][1]
        },
    }


def paired(faults, arm):
    rng = random.Random(83511)
    by_group = {}
    for group, hits, _ in faults:
        by_group.setdefault(group, []).append(hits["flow"] - hits[arm])
    draws = sorted(
        sum(sum(rng.choices(d, k=len(d))) for d in by_group.values()) / len(faults)
        for _ in range(5000)
    )
    return draws[125], draws[4874]


def run(mode):
    module, groups, seed, count = population(mode)
    records, observations, predictions, status, structures = [], [], [], [], []
    costs = {}
    start = time.process_time()
    with capture() as collector, observe(module) as evidence:
        for index, group in enumerate(groups):
            for i in range(count):
                key = seed + index * count + i
                if mode == "pair":
                    variants, truth = module._trial(collector, group, key, True)
                    windows = variants["status"]
                elif mode == "paths":
                    windows, truth, _ = module.fixed_workload(collector, group, key)
                else:
                    windows, truth = module.trial(collector, group, key)
                if len(evidence) != 2:
                    raise ValueError("unpaired export")
                observations.append(digest([windows, evidence]))
                structures.append(structural(windows))
                ranks = {}
                for name in ("status", *ARMS):
                    tick = time.perf_counter_ns()
                    data = (
                        windows
                        if name == "status"
                        else [
                            project(rows, links, ARMS[name])
                            for rows, links in zip(windows, evidence, strict=True)
                        ]
                    )
                    if (
                        mode == "pair"
                        and name == "strict"
                        and data != variants["linked"]
                    ):
                        raise ValueError("identity comparator drift")
                    primary, simple = scoring(data, fixed=mode != "pair")
                    costs.setdefault(name, []).append(
                        (time.perf_counter_ns() - tick) / 1e6
                    )
                    if name == "status":
                        status.append(digest((primary, simple)))
                    ranks[name] = primary
                    ranks[name + "_leaf"] = simple
                evidence.clear()
                predictions.append(digest(ranks))
                hits = {k: credit(v, truth) for k, v in ranks.items()}
                records.append(
                    (group, hits, {k: int(bool(v)) for k, v in ranks.items()})
                )
            print(group, "scored", count, flush=True)
    if mode == "fresh":
        baseline = json.loads((LAB / "baseline.json").read_text())
        if (
            digest(structures) != baseline["structure"]
            or digest(status) != baseline["forecasts"]
        ):
            raise ValueError("baseline or structural input drift")
    by_group = {g: summary([r for r in records if r[0] == g]) for g in groups}
    controls = {"stable", "mix", "noise"}
    faults = [r for r in records if r[0] not in controls]
    if mode != "fresh":
        receipt = "paths" if mode == "paths" else "continuity"
        prior = json.loads(
            Path(f"docs/engineering/titan_omega_v/{receipt}.json").read_text()
        )
        for g in groups:
            if mode == "paths":
                prev = prior["by_group"][g]["paths"]
                if (
                    by_group[g]["status"]["hits"],
                    by_group[g]["status"]["decisions"],
                ) != (prev["hits"], prev["referrals"]):
                    raise ValueError("exposed plan result drift")
            else:
                for name, previous in (("status", "status"), ("strict", "linked")):
                    prev = prior["groups"][g]
                    if (by_group[g][name]["hits"], by_group[g][name]["decisions"]) != (
                        prev[previous],
                        prev[previous + "_referrals"],
                    ):
                        raise ValueError("exposed pair result drift")
    files = sources(
        __file__,
        module.__file__,
        "scripts/omega6_score.py",
        "backend/evaluation/exception_flow.py",
    )
    protocol = (
        Path("docs/engineering/titan_omega_vi/protocol.md")
        .read_bytes()
        .replace(b"\r\n", b"\n")
    )
    files["omega6_protocol"] = hashlib.sha256(protocol).hexdigest()
    report = {
        "sources": files,
        "seed": seed,
        "raw_and_links": digest(observations),
        "structure": digest(structures),
        "status_predictions": digest(status),
        "forecasts": digest(predictions),
        "grades": digest(records),
        "cpu_s": time.process_time() - start,
        "scoring_ms": {
            k: [statistics.median(v), sorted(v)[int(len(v) * 0.95)]]
            for k, v in costs.items()
        },
        "faults": summary(faults),
        "controls": summary([r for r in records if r[0] in controls]),
        "paired_95": {
            k: paired(faults, k) for k in ("status", "strict", "context", "flow_leaf")
        },
        "groups": by_group,
    }
    (LAB / (mode + ".json")).write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"], report["controls"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["paths", "pair", "fresh"])
    LAB.mkdir(parents=True, exist_ok=True)
    run(parser.parse_args().mode)
