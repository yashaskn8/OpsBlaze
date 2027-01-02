"""Fresh local fallback runs on two previously unused Python parser entry points."""

import ipaddress
import json
import random
import sys
from contextlib import ExitStack
from unittest.mock import patch

from backend import telemetry
from backend.evaluation.repeated_translation import (
    FallbackGroup,
    RepeatedFrame,
    attempt_markers,
)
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
    windows, plans = [], []
    successful_attempts = []
    current_attempts = []
    primary_share = rng.random()
    incident_rate = rng.uniform(0.18, 0.66)

    def trace_attempt(fn):
        def call(*args, **kwargs):
            with telemetry.trace_operation(decoder) as span:
                current_attempts.append(span.get_span_context().span_id)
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
                        current_attempts.clear()
                        parse(data)
                        # Only a normally returned, explicitly wrapped parse invocation
                        # identifies its two actual alternatives. No name-based grouping.
                        if len(current_attempts) > 1:
                            successful_attempts.append(tuple(current_attempts))
                        int(check)
                except ValueError:
                    if not faulty or group not in ("failed", "validation"):
                        raise
                    failed += 1
            spans = collector.get_finished_spans()
            # _rows uses completion-order span IDs and trace-first-seen labels.
            trace_ids = {}
            keys = {}
            prefix = "post" if post else "pre"
            for index, span in enumerate(spans):
                trace = trace_ids.setdefault(
                    span.context.trace_id, prefix + str(len(trace_ids))
                )
                keys[span.context.span_id] = (trace, str(index))
            plans.append(
                [
                    FallbackGroup(
                        tuple(keys[sid] for sid in attempt), keys[attempt[-1]]
                    )
                    for attempt in successful_attempts
                ]
            )
            successful_attempts.clear()
            windows.append(_rows(collector, rng, prefix, False))
    if bool(failed) != (group in ("failed", "validation")):
        raise ValueError("unexpected intervention")
    return windows, plans, {"failed": decoder, "validation": gateway}.get(group)


def main():
    records, predictions, observations = [], [], []
    with (
        capture() as collector,
        observe(sys.modules[__name__], RepeatedFrame) as evidence,
    ):
        for kind in ("Network", "Interface"):
            for group in GROUPS:
                for _ in range(32):
                    windows, plans, truth = trial(
                        collector, kind, group, SEED + len(records)
                    )
                    plan_receipts = [
                        [(g.members, g.successful) for g in plan] for plan in plans
                    ]
                    observations.append(
                        digest([structural(windows), evidence, plan_receipts])
                    )
                    links = [
                        views(w, p)[1] for w, p in zip(windows, evidence, strict=True)
                    ]
                    ranks = {}
                    for method, data in (
                        ("any", windows),
                        (
                            "all",
                            [
                                attempt_markers(
                                    w,
                                    fallback_groups=plan,
                                    links={(r[0], r[1]): observed.get(r[1]) for r in w},
                                )
                                for w, plan, observed in zip(
                                    windows, plans, links, strict=True
                                )
                            ],
                        ),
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
