"""Replay all exposed Nezha onsets. Use only opaque site identity from the log header."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from backend.investigator.execution_path import PathWindow, path_window
from scripts.omega3_nezha import replay_cases
from scripts.omega3_nezha_observations import BASE, CACHE
from scripts.omega4_score import LAB, credit, digest, predict, sources
from scripts.titan_hardening_nezha_eval import (
    _norm_svc,
    _parse_time_col,
    _tie_aware_score,
)

HEADER = re.compile(r'^\{"log":"\d\d:\d\d:\d\d\.\d+ +([A-Z]+) +([\w.$]+#\d+) +TraceID:')
FROZEN = "76e0426c4c7c70607988faec22de8b6812437e3f0dc4dd55cb6963b06bb8b572"


def _read(dt, kind, fetch):
    name = dt.strftime("%Y-%m-%d-%H_%M") + f"_{kind}.csv"
    expected = json.loads((Path(".venv/o3/minutes") / (name + ".json")).read_text())[
        "sha256"
    ]
    path = LAB / name
    if not path.exists() and fetch:
        data = bytearray()
        with httpx.stream(
            "GET", f"{BASE}/{name[:10]}/{kind}/{name[11:]}", timeout=45
        ) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > 32_000_000:
                    raise ValueError("oversize source")
                data.extend(chunk)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("unexpected public source")
        path.write_bytes(data)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("different observation bytes")
    yield from csv.DictReader(io.StringIO(data.decode("utf-8-sig")))


def windows(t0, fetch=False):
    """Separate entire traces by actual nanosecond times, not file names."""
    times = [datetime.fromtimestamp(t0, UTC) + timedelta(minutes=j) for j in range(3)]
    boundary = int(t0) * 10**9
    sites, spans = ([], []), ([], [])
    for dt in times:
        for row in _read(dt, "log", fetch):
            match = HEADER.match(row["Log"][:256])
            if match:
                side = int(int(row["TimeUnixNano"]) >= boundary)
                key = row["TraceID"], row["SpanID"], _norm_svc(row["PodName"])
                sites[side].append((*key, match[2]))
                if match[1] in ("ERROR", "FATAL", "SEVERE"):
                    sites[side].append((*key, "error"))
    if not any(sites):
        return path_window([], []), path_window([], [])
    seen = (set(), set())
    for dt in times:
        for row in _read(dt, "trace", fetch):
            trace = row["TraceID"]
            start, end = int(row["StartTimeUnixNano"]), int(row["EndTimeUnixNano"])
            if end < start:
                continue
            side = int(start >= boundary)
            seen[side].add(trace)
            seen[int(end >= boundary)].add(trace)
            spans[side].append(
                (
                    trace,
                    row["SpanID"],
                    row["ParentID"],
                    _norm_svc(row["PodName"]),
                    row["OperationName"],
                )
            )
    crossing = seen[0] & seen[1]
    return tuple(
        path_window((r for r in spans[i] if r[0] not in crossing), sites[i])
        for i in range(2)
    )


def _extend(ref, window):
    # References need no parent links. A repeated trace is still a single trial.
    for a, b in ((ref.calls, window.calls), (ref.hits, window.hits)):
        for key, traces in b.items():
            a.setdefault(key, set()).update(traces)


def main(fetch=False):
    LAB.mkdir(exist_ok=True, parents=True)
    cases, manifests, _ = replay_cases()
    fallback = "posthoc_no_self_veto"
    if digest([c[fallback] for c in cases]) != FROZEN:
        raise ValueError("baseline drift")
    predictions, local_only = [], []
    for path in sorted((CACHE / "nezha_rca").glob("*-fault_list.json")):
        ref = PathWindow({}, {}, {})
        entries = json.loads(path.read_text(encoding="utf-8"))
        for _, group in sorted(entries.items()):
            for event in group:
                pre, inc = windows(_parse_time_col(event["inject_time"]), fetch)
                local_only.append(predict(pre, inc)["path"])
                _extend(ref, pre)
                predictions.append(predict(ref, inc))
    pairs, guarded_pairs = Counter(), Counter()
    for case, ranks, immediate in zip(cases, predictions, local_only, strict=True):
        case.update(ranks)
        case["combined"] = ranks["path"] or case[fallback]
        # Exploratory comparison after a latency regression in path-first fusion.
        # Reuse the original latency selector before considering checkpoint loss.
        for mode, rank in {**ranks, "immediate": immediate}.items():
            case["latency_first_" + mode] = (
                case[fallback] if case["latency_selected"] or not rank else rank
            )
        delta = credit(case["latency_first_path"], case["gt_svc"]) - credit(
            case[fallback], case["gt_svc"]
        )
        guarded_pairs["win" if delta > 0 else "loss" if delta < 0 else "equal"] += 1
        change = credit(case["combined"], case["gt_svc"]) - credit(
            case[fallback], case["gt_svc"]
        )
        pairs["win" if change > 0 else "loss" if change < 0 else "equal"] += 1
    report = {
        "sources": sources(),
        "pairs": dict(pairs),
        "latency_first_pairs": dict(guarded_pairs),
        "latency_first_hash": digest([c["latency_first_path"] for c in cases]),
        "observation_hash": hashlib.sha256("".join(manifests).encode()).hexdigest(),
        "predictions": digest(predictions),
        "fallback": FROZEN,
    }
    for group in ("all", "online_boutique", "trainticket"):
        subset = [c for c in cases if group == "all" or c["system"] == group]
        report[group] = {}
        for key in (
            "adaptive_unsupervised",
            "corrected_candidate",
            fallback,
            *predictions[0],
            "combined",
            *("latency_first_" + mode for mode in (*predictions[0], "immediate")),
        ):
            summary = _tie_aware_score(subset, key)
            summary["decisions"] = sum(bool(c[key]) for c in subset)
            report[group][key] = summary
            print(group, key, summary["top1"], summary["by_fault_type_top1"])
    (LAB / "exposed.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    csv.field_size_limit(2_000_000)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fetch", action="store_true", help="cache missing public CSVs under .venv/o4"
    )
    main(parser.parse_args().fetch)
