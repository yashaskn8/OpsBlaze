"""Controlled parser transfer. Counterfactuals are limited to these pure local calls."""

import configparser
import hashlib
import ipaddress
import json
import random
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from backend import telemetry
from scripts.omega4_score import credit, digest
from scripts.omega5_score import sources
from scripts.omega5_workload import _rows, capture
from scripts.omega6_eval import ARMS, observe, project, summary
from scripts.omega6_score import LAB, scoring

SEED = 11420601
REPEATS = 12
LIBRARIES = ("json", "ipv4", "ini")
SINGLE = ("direct", "delayed", "implicit", "recovered", "cleanup")
GROUPS = (*SINGLE, "noise", "stable", "dual")
FORMAT_ERRORS = (ValueError, configparser.InterpolationMissingOptionError, RuntimeError)


def decoder(family, watch):
    # Exercise the libraries' actual exception translation code. Only the
    # input-consuming call gains a scope. No wrapper logic inspects labels.
    if family == "json":
        parser = json.JSONDecoder()
        scan = parser.scan_once

        def read(*args):
            with watch():
                return scan(*args)

        parser.scan_once = read
        return parser.decode, "17", "?"

    if family == "ipv4":

        class Address(ipaddress.IPv4Address):
            @classmethod
            def _parse_octet(cls, text):
                with watch():
                    return super()._parse_octet(text)

        return Address, "127.0.0.1", "127.0.0.499"

    class Options(dict):
        def __getitem__(self, key):
            with watch():
                return super().__getitem__(key)

    parser = configparser.ConfigParser()
    parser.read_dict({"s": {"option": "%(token)s"}})

    def interpolate(data):
        return configparser.BasicInterpolation().before_get(
            parser, "s", "option", "%(token)s", Options(data)
        )

    return interpolate, {"token": "17"}, {}


def operation(read, policy, names, scope, inputs):
    value, check, auxiliary = inputs
    gateway, wrapper, _, cleanup = names
    try:
        with scope(gateway):
            try:
                rejected = False
                try:
                    with scope(wrapper):
                        read(value)
                except FORMAT_ERRORS:
                    if policy == "required":
                        raise
                    if policy == "translate":
                        raise RuntimeError
                    rejected = policy == "defer"
                int(check)
                if rejected:
                    raise RuntimeError from None
            finally:
                try:
                    with scope(cleanup):
                        int(auxiliary)
                except ValueError:
                    pass
    except FORMAT_ERRORS:
        return False
    return True


def repair(run, observed, reference, owners):
    # Only the three synthetic input fields are varied. The evaluator never
    # changes the program's recovery policy or the exogenous failure schedule.
    scores = dict.fromkeys(owners, 0)
    calls = 0
    for record, valid in zip(observed, reference, strict=True):
        if run(record):
            calls += 1
            continue
        fixes = []
        for i, owner in enumerate(owners):
            probe = (*record[:i], valid[i], *record[i + 1 :])
            if run(probe):
                fixes.append(owner)
        calls += 4
        if len(fixes) == 1:
            scores[fixes[0]] += 1
    ordered = sorted(scores.items(), key=lambda x: -x[1])
    return (ordered if ordered[0][1] > ordered[1][1] else []), calls


def trial(collector, family, group, seed):
    rng = random.Random(seed)
    names = rng.sample(sorted(telemetry.OPERATIONS), 4)
    source = names[2]
    read, valid, invalid = decoder(family, lambda: telemetry.trace_operation(source))
    clean = (valid, "3", "9")
    policy = {"recovered": "fallback", "delayed": "defer", "implicit": "translate"}.get(
        group, "required"
    )
    failures = 0
    rate = rng.uniform(0.12, 0.50)
    windows, pairs = [], []
    for changed in (False, True):
        inputs = []
        for _ in range(80):
            bad = changed and group != "stable" and rng.random() < rate
            data = (
                invalid if bad and group not in ("cleanup", "noise") else valid,
                "?" if bad and group in ("cleanup", "recovered", "dual") else clean[1],
                "?" if bad or rng.random() < 0.12 else clean[2],
            )
            inputs.append(data)
            ok = operation(read, policy, names, telemetry.trace_operation, data)
            if ok != (not bad or group == "noise"):
                raise ValueError("unexpected application behavior")
            failures += int(not ok)
        pairs.append(inputs)
        windows.append(_rows(collector, rng, "b" if changed else "a", False))
    if not failures and group not in ("stable", "noise"):
        raise ValueError("unexercised intervention")
    # The independent intervention arm uses the same pure library, fresh
    # parser instances and no tracer. No fault label enters the repair rule.
    isolated, _, _ = decoder(family, nullcontext)

    def run(record):
        return operation(isolated, policy, names, lambda _name: nullcontext(), record)

    start = time.perf_counter_ns()
    ranking, calls = repair(run, pairs[1], pairs[0], (source, names[0], names[3]))
    cost = time.perf_counter_ns() - start
    if calls != 80 + 3 * failures:
        raise ValueError("baseline mismatch on replay")
    truth = names[0] if group in ("cleanup", "recovered") else source
    return windows, ranking, calls, cost, truth if group in SINGLE else None


def main():
    records, inputs, forecasts = [], [], []
    start = time.process_time()
    replay_ns = extra_calls = 0
    with capture() as collector, observe(sys.modules[__name__]) as evidence:
        for family in LIBRARIES:
            for group in GROUPS:
                for _ in range(REPEATS):
                    windows, ranking, calls, cost, truth = trial(
                        collector, family, group, SEED + len(records)
                    )
                    inputs.append(digest([windows, evidence]))
                    extra_calls += calls
                    replay_ns += cost
                    ranks = {"repair": ranking}
                    for name in ("status", *ARMS):
                        data = (
                            windows
                            if name == "status"
                            else [
                                project(w, links, ARMS[name])
                                for w, links in zip(windows, evidence, strict=True)
                            ]
                        )
                        ranks[name], ranks[name + "_leaf"] = scoring(data)
                    evidence.clear()
                    forecasts.append(digest(ranks))
                    records.append(
                        (
                            group,
                            {k: credit(v, truth) for k, v in ranks.items()},
                            {k: int(bool(v)) for k, v in ranks.items()},
                            family,
                        )
                    )
            print(family, flush=True)
    singles = [r for r in records if r[0] in SINGLE]
    report = {
        "sources": sources(
            __file__,
            "backend/evaluation/exception_flow.py",
            "scripts/omega6_eval.py",
            "scripts/omega6_score.py",
        ),
        "protocol": hashlib.sha256(
            Path("docs/engineering/titan_omega_vi/transfer_protocol.md")
            .read_bytes()
            .replace(b"\r\n", b"\n")
        ).hexdigest(),
        "seed": SEED,
        "observations": digest(inputs),
        "forecasts": digest(forecasts),
        "grades": digest(records),
        "cpu_s": time.process_time() - start,
        "replay_calls": extra_calls,
        "replay_seconds": replay_ns / 1e9,
        "faults": summary(singles),
        "by_library": {
            lib: summary([r for r in singles if r[3] == lib]) for lib in LIBRARIES
        },
        "groups": {g: summary([r for r in records if r[0] == g]) for g in GROUPS},
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "transfer.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"])


if __name__ == "__main__":
    main()
