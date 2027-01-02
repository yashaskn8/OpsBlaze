"""Single-process CPython library transfer. The library functions handle translation."""

import argparse
import io
import ipaddress
import json
import random
import statistics
import sys
import time
import zipfile
from collections import defaultdict
from contextlib import ExitStack, nullcontext
from unittest.mock import patch

from backend import telemetry
from backend.evaluation.local_translation import original_relation
from backend.evaluation.repeated_translation import RepeatedFrame, collapse_retries
from scripts.omega4_score import credit, digest
from scripts.omega5_workload import _rows, capture
from scripts.omega6_eval import observe, summary
from scripts.omega6_score import structural
from scripts.omega7_baseline import DOCS, LAB, baselines, fingerprint, grade
from scripts.omega7_score import POLICIES

SEED = 152669584
GROUPS = (
    "conversion",
    "statistic",
    "io",
    "fallback",
    "validation",
    "archive",
    "noise",
    "valid",
)
ERRORS = (
    argparse.ArgumentError,
    statistics.StatisticsError,
    zipfile.BadZipFile,
    ValueError,
)


def setup(group, names, scope, stack):
    def wrap(call):
        def checked(*args, **kwargs):
            with scope(names[1]):
                return call(*args, **kwargs)

        return checked

    if group in ("fallback", "valid"):
        for key in ("IPv4Address", "IPv6Address"):
            stack.enter_context(
                patch.object(ipaddress, key, wrap(getattr(ipaddress, key)))
            )

        def parse(data, _):
            ipaddress.ip_address(data)

        return (
            parse,
            ("::1", True),
            ("invalid" if group == "fallback" else "127.0.0.1", True),
        )

    if group == "statistic":
        stack.enter_context(patch.object(statistics, "log", wrap(statistics.log)))

        def aggregate(data, _):
            statistics.geometric_mean([data, 1.0])

        return aggregate, (1, True), (-1, True)

    if group in ("io", "archive"):
        source = io.BytesIO()
        with zipfile.ZipFile(source, "w") as zf:
            zf.writestr("value", "ok")

        class Stream(io.BytesIO):
            def seek(self, offset, whence=0):
                with scope(names[1]):
                    if self.failed:
                        raise OSError
                    return super().seek(offset, whence)

        def read(failed, valid):
            stream = Stream(source.getvalue() if valid else b"invalid")
            stream.failed = failed
            with zipfile.ZipFile(stream) as archive:
                archive.namelist()

        return read, (False, True), (group == "io", group != "archive")

    convert = wrap(int)

    def recover(value):
        try:
            return convert(value)
        except ValueError:
            return 1

    parser = argparse.ArgumentParser(exit_on_error=False, add_help=False)
    action = parser.add_argument(
        "value", type=convert if group == "conversion" else recover
    )

    def parse_arg(data, valid):
        action.choices = (1,) if valid else (2,)
        parser.parse_args([data])

    return parse_arg, ("1", True), ("invalid", group != "validation")


def succeeds(read, inputs, name, scope):
    try:
        with scope(name):
            read(*inputs)
        return True
    except ERRORS:
        return False


def sample(collector, group, seed):
    rng = random.Random(seed)
    names = rng.sample(sorted(telemetry.OPERATIONS), 2)
    rate = rng.uniform(0.2, 0.72)
    windows = []
    failed = 0
    with ExitStack() as stack:
        read, clean, damaged = setup(group, names, telemetry.trace_operation, stack)
        for post in (False, True):
            for _ in range(64):
                incident = post and rng.random() < rate
                if not succeeds(
                    read,
                    damaged if incident else clean,
                    names[0],
                    telemetry.trace_operation,
                ):
                    if not incident:
                        raise ValueError("invalid reference")
                    failed += 1
            windows.append(_rows(collector, rng, "post" if post else "pre", False))
    if bool(failed) != (group not in ("noise", "valid")):
        raise ValueError("unexpected control")
    if not failed:
        return windows, None
    # Independent oracle. Restore one input at a time without telemetry.
    with ExitStack() as stack:
        read, clean, damaged = setup(group, names, nullcontext, stack)
        fixes = [
            names[1 - i]
            for i in range(2)
            if succeeds(
                read, (*damaged[:i], clean[i], *damaged[i + 1 :]), names[0], nullcontext
            )
        ]
    if len(fixes) != 1:
        raise ValueError("non-unique ground truth")
    return windows, fixes[0]


def views(rows, links):
    grouped, independent = {}, {}
    routes = defaultdict(dict)
    for trace, key, parent, service, op, _, _, status in rows:
        if parent is not None and status == "ERROR":
            routes[trace, parent][key] = service, op
    for calls in routes.values():
        part = {k: links[k] for k in calls if k in links}
        grouped.update(collapse_retries(part, calls))
        # Remove all new joint candidates for the single-attempt comparator.
        independent.update(collapse_retries(part, {}))
    return independent, grouped


def main():
    grades, observations, predictions = [], [], []
    start = time.process_time()
    with capture() as collector, observe(sys.modules[__name__], RepeatedFrame) as links:
        for group in GROUPS:
            for _ in range(24):
                windows, truth = sample(collector, group, SEED + len(grades))
                observations.append(digest([structural(windows), links]))
                single, grouped = zip(
                    *(views(w, p) for w, p in zip(windows, links, strict=True)),
                    strict=True,
                )
                raw = [
                    {k: original_relation(v) for k, v in part.items()}
                    for part in single
                ]
                ranks = baselines(windows, raw)
                for name, policy in POLICIES.items():
                    ranks[name], ranks[name + "_leaf"] = grade(windows, single, policy)
                ranks["grouped"], ranks["grouped_leaf"] = grade(
                    windows, grouped, POLICIES["permissive"]
                )
                predictions.append(digest(ranks))
                grades.append(
                    (
                        group,
                        {k: credit(v, truth) for k, v in ranks.items()},
                        {k: int(bool(v)) for k, v in ranks.items()},
                    )
                )
                links.clear()
            print(group, flush=True)
    report = {
        "seed": SEED,
        "observations": digest(observations),
        "predictions": digest(predictions),
        "grades": digest(grades),
        "protocol": fingerprint(DOCS / "library_protocol.md"),
        "source": fingerprint(__file__),
        "cpu_seconds": time.process_time() - start,
        "faults": summary(grades[:-48]),
        "controls": summary(grades[-48:]),
        "groups": {g: summary([r for r in grades if r[0] == g]) for g in GROUPS},
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "libraries.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["faults"])


if __name__ == "__main__":
    main()
