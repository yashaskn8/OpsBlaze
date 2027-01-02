"""Fresh local fallback runs on two previously unused Python parser entry points."""

import ipaddress
import json
import random
import sys
from contextlib import ExitStack
from unittest.mock import patch

from backend import telemetry
from backend.evaluation.repeated_translation import RepeatedFrame, attempt_markers
from scripts.omega4_score import credit, digest
from scripts.omega5_workload import _rows, capture
from scripts.omega6_eval import observe, summary
from scripts.omega6_score import structural
from scripts.omega7_baseline import LAB, fingerprint, grade
from scripts.omega7_libraries import views
from scripts.omega7_score import POLICIES

SEED = 94629131
GROUPS = ("failed", "validation", "shift", "stable")


def trial(collector, kind, group, seed):
    rng = random.Random(seed)
    gateway, decoder = rng.sample(sorted(telemetry.OPERATIONS), 2)
    parse = getattr(ipaddress, "ip_" + kind.lower())
    windows = []
    primary_share = rng.random()
    incident_rate = rng.uniform(0.18, 0.66)

    def trace_attempt(fn):
        def call(*args, **kwargs):
            with telemetry.trace_operation(decoder):
                return fn(*args, **kwargs)

        return call

    failed = 0
    with ExitStack() as stack:
        for version in ("IPv4", "IPv6"):
            name = version + kind
            stack.enter_context(
                patch.object(ipaddress, name, trace_attempt(getattr(ipaddress, name)))
            )
        for post in (False, True):
            for _ in range(80):
                faulty = post and rng.random() < incident_rate
                share = (
                    1 - primary_share if post and group == "shift" else primary_share
                )
                normal = "127.0.0.0/8" if rng.random() < share else "2001:db8::/32"
                data = "invalid" if faulty and group == "failed" else normal
                check = "?" if faulty and group == "validation" else "1"
                try:
                    with telemetry.trace_operation(gateway):
                        parse(data)
                        int(check)
                except ValueError:
                    if not faulty or group not in ("failed", "validation"):
                        raise
                    failed += 1
            windows.append(_rows(collector, rng, "post" if post else "pre", False))
    if bool(failed) != (group in ("failed", "validation")):
        raise ValueError("unexpected intervention")
    return windows, {"failed": decoder, "validation": gateway}.get(group)


def main():
    records, predictions, observations = [], [], []
    with (
        capture() as collector,
        observe(sys.modules[__name__], RepeatedFrame) as evidence,
    ):
        for kind in ("Network", "Interface"):
            for group in GROUPS:
                for _ in range(32):
                    windows, truth = trial(collector, kind, group, SEED + len(records))
                    observations.append(digest([structural(windows), evidence]))
                    links = [
                        views(w, p)[1] for w, p in zip(windows, evidence, strict=True)
                    ]
                    ranks = {}
                    for method, data in (
                        ("any", windows),
                        ("all", [attempt_markers(w) for w in windows]),
                    ):
                        ranks[method], ranks[method + "_leaf"] = grade(
                            data, links, POLICIES["permissive"]
                        )
                    predictions.append(digest(ranks))
                    records.append(
                        (
                            group,
                            {k: credit(v, truth) for k, v in ranks.items()},
                            {k: int(bool(v)) for k, v in ranks.items()},
                            kind,
                        )
                    )
                    evidence.clear()
    report = {
        "seed": SEED,
        "source": fingerprint(__file__),
        "structure": digest(observations),
        "predictions": digest(predictions),
        "grades": digest(records),
        "groups": {g: summary([r for r in records if r[0] == g]) for g in GROUPS},
        "by_parser": {
            kind: summary([r for r in records if r[3] == kind and r[0] in GROUPS[:2]])
            for kind in ("Network", "Interface")
        },
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "retries.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["groups"])


if __name__ == "__main__":
    main()
