"""Owner-controlled real CPython parser requests. Freeze before model change."""

import argparse
import json
import random
import time
import tomllib
from collections import Counter
from pathlib import Path

from backend.evaluation.branch_frontier import assess_branch_frontiers
from backend.evaluation.failure_origin import collect_requests, rank_changed_origins


def sample(prefix, phase, kind, seed):
    rng = random.Random(seed)
    rows = []
    inventory = {}
    # Fixed pre-execution call-plan roster. The roster is determined independently
    # from results, and includes the two different-depth branches + a handled-noise child.
    plan = (
        ("g", None, "entry", "request"),
        ("a", "g", "json-service", "parse"),
        ("p", "g", "proxy", "forward"),
        ("b", "p", "toml-service", "parse"),
        ("n", "g", "noise", "parse"),
    )
    for i in range(80):
        tid = f"{prefix}-{i}"
        inventory[tid] = plan
        fail = phase == "after" and i % 4 != 0
        first = fail and kind in (
            "joint",
            "single-a",
            "joint-missing",
            "joint-missing-root",
            "joint-censored",
            "joint-sparse",
            "joint-unknown",
        )
        second = fail and kind in (
            "joint",
            "single-b",
            "joint-missing",
            "joint-missing-root",
            "joint-censored",
            "joint-sparse",
            "joint-unknown",
        )
        noise = (i % 5 == 0) if kind != "noise-rise" or phase == "before" else i % 5 < 3
        started = time.perf_counter_ns()

        def observe(sid, parent, service, op, fn, *, tid=tid, started=started):
            t0 = time.perf_counter_ns()
            try:
                fn()
                status = "OK"
            except (ValueError, tomllib.TOMLDecodeError):
                status = "ERROR"
            t1 = time.perf_counter_ns()
            rows.append(
                (
                    tid,
                    sid,
                    parent,
                    service,
                    op,
                    (t0 - started) / 1e9,
                    (t1 - t0) / 1000,
                    status,
                )
            )
            return status

        a = observe(
            "a",
            "g",
            "json-service",
            "parse",
            lambda first=first: json.loads("[" if first else "[]"),
        )
        pstart = time.perf_counter_ns()
        b = observe(
            "b",
            "p",
            "toml-service",
            "parse",
            lambda second=second: tomllib.loads("n =" if second else "n = 1"),
        )
        pend = time.perf_counter_ns()
        rows.append(
            (
                tid,
                "p",
                "g",
                "proxy",
                "forward",
                (pstart - started) / 1e9,
                (pend - pstart) / 1000,
                b,
            )
        )
        observe(
            "n",
            "g",
            "noise",
            "parse",
            lambda noise=noise: json.loads("[" if noise else "[]"),
        )
        ended = time.perf_counter_ns()
        rows.append(
            (
                tid,
                "g",
                None,
                "entry",
                "request",
                0,
                (ended - started) / 1000,
                "ERROR" if "ERROR" in (a, b) else "OK",
            )
        )
        # independent true request inventory persists even if collector loses rows.
        if kind == "joint-missing" and phase == "after" and i % 20 == 0:
            rows[:] = [r for r in rows if not (r[0] == tid and r[1] == "b")]
        if kind == "joint-missing-root" and phase == "after" and i % 20 == 0:
            rows[:] = [r for r in rows if not (r[0] == tid and r[1] == "g")]
        if kind == "joint-censored" and phase == "before" and i % 20 != 0:
            rows[:] = [r for r in rows if r[0] != tid]
        if kind == "joint-sparse" and phase == "after" and i % 20 != 0:
            rows[:] = [r for r in rows if r[0] != tid]
        if kind == "joint-unknown" and phase == "after" and i % 20 == 0:
            rows[:] = [
                (*r[:-1], "UNSET") if r[0] == tid and r[1] == "b" else r for r in rows
            ]
    rng.shuffle(rows)
    return rows, inventory


def main():
    cases = []
    for seed in range(4):
        for kind in (
            "joint",
            "single-a",
            "single-b",
            "joint-missing",
            "joint-missing-root",
            "joint-censored",
            "joint-sparse",
            "joint-unknown",
            "healthy",
            "noise-rise",
        ):
            prefix = f"{kind}-{seed}"
            before, bi = sample(prefix + "-pre", "before", kind, seed)
            after, ai = sample(prefix + "-post", "after", kind, seed)
            roots = (
                ["json-service", "toml-service"]
                if kind.startswith("joint")
                else ["json-service"]
                if kind == "single-a"
                else ["toml-service"]
                if kind == "single-b"
                else []
            )
            cases.append(
                {
                    "kind": kind,
                    "seed": seed,
                    "before": before,
                    "after": after,
                    "bi": bi,
                    "ai": ai,
                    "roots": roots,
                }
            )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.exists() and any(output.iterdir()):
        parser.error("preserve prior receipts; choose an absent or empty directory")
    output.mkdir(parents=True, exist_ok=True)
    (output / "frozen.json").write_text(
        json.dumps(cases, separators=(",", ":")), encoding="utf-8"
    )
    totals = {"legacy": Counter(), "branch": Counter()}
    decisions = []
    for case in cases:
        actual = set(case["roots"])
        old, new = (collect_requests(map(tuple, case[k])) for k in ("before", "after"))
        legacy = rank_changed_origins(
            old, new, separate_background=True, fixed_paths=True
        )
        result = assess_branch_frontiers(
            map(tuple, case["before"]),
            map(tuple, case["after"]),
            before_inventory=case["bi"],
            after_inventory=case["ai"],
        )
        for key, predicted in (
            ("legacy", {s for s, _ in legacy}),
            ("branch", set(result["candidate_sites"])),
        ):
            totals[key]["cases"] += 1
            totals[key]["exact"] += predicted == actual
            totals[key]["tp"] += len(predicted & actual)
            totals[key]["fp"] += len(predicted - actual)
            totals[key]["fn"] += len(actual - predicted)
        decisions.append(
            {
                "kind": case["kind"],
                "seed": case["seed"],
                "expected": case["roots"],
                "legacy": legacy,
                "branch": result,
            }
        )
    receipt = {
        "totals": {k: dict(v) for k, v in totals.items()},
        "decisions": decisions,
        "requests": sum(len(c["bi"]) + len(c["ai"]) for c in cases),
        "invalid_causal_certifications": sum(
            bool(d["branch"]["causal_certifications"]) for d in decisions
        ),
    }
    (output / "results.json").write_text(
        json.dumps(receipt, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "totals": receipt["totals"],
                "requests": receipt["requests"],
                "invalid_causal_certifications": receipt[
                    "invalid_causal_certifications"
                ],
            }
        )
    )


if __name__ == "__main__":
    main()
