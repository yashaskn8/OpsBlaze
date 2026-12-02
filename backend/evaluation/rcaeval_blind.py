"""Offline adapter for the RCAEval 1.12.3 blind-task protocol.

Reads only exported task metadata and metrics; never reads labels or raw
answer-bearing dataset paths. Reports indicator ranks for official scoring.
"""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import time

from backend.evaluation.benchmark_runner import MAX_BYTES, MAX_CASES, parse_json, read_pinned
from backend.evaluation.telemetry_benchmark import MAX_SAMPLES, finite, temporal_scores

MAX_INDICATORS = 2048
CASE_ID = re.compile(r"[a-z0-9-]{1,80}")


def confined_file(root, relative):
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("task path outside blind view")
    if not path.is_file():
        raise ValueError("missing task file")
    return path


def read_bounded(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("task file exceeds byte limit")
    return raw


def metric_columns(header):
    columns = {}
    for i, name in enumerate(header):
        if name in ("time", "time.1") or name.endswith("_latency-50"):
            continue
        normalized = name.removesuffix("-90") if name.endswith("_latency-90") else name
        if normalized in columns:
            raise ValueError("ambiguous indicator identity")
        columns[normalized] = i
    return columns


def rank_case(task, raw, policy):
    indicators = task["candidate_indicators"]
    if (not isinstance(indicators, list) or not 1 <= len(indicators) <= MAX_INDICATORS
            or any(not isinstance(name, str) or not name for name in indicators)
            or len(set(indicators)) != len(indicators)):
        raise ValueError("invalid candidate vocabulary")
    onset = task["inject_time"]
    window, horizon = policy["window"], policy["horizon"]
    standard = task["standard_window"]
    if (type(onset) is not int or onset - window < standard["start"]
            or onset + horizon - 1 > standard["end"]):
        raise ValueError("requested policy outside declared observation window")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(reader)
    if "time" not in header or len(header) > MAX_INDICATORS + 3:
        raise ValueError("invalid metrics header")
    columns = metric_columns(header)
    if set(indicators) != set(columns):
        raise ValueError("metrics disagree with declared indicator vocabulary")
    time_index = header.index("time")
    rows = {}
    for index, row in enumerate(reader):
        if index >= MAX_SAMPLES or len(row) != len(header):
            raise ValueError("invalid or oversized metrics table")
        stamp = float(row[time_index])
        if not math.isfinite(stamp) or not stamp.is_integer():
            raise ValueError("invalid metric timestamp")
        if onset - window <= stamp < onset + horizon:
            if stamp in rows:
                raise ValueError("duplicate timestamp in analysis window")
            rows[int(stamp)] = row
    if set(rows) != set(range(onset - window, onset + horizon)):
        raise ValueError("incomplete analysis time grid")
    scores = {}
    missing = 0
    for name in indicators:
        try:
            values = [float(rows[stamp][columns[name]])
                      for stamp in range(onset - window, onset + horizon)]
        except ValueError:
            missing += 1
            continue
        if not all(finite(value) for value in values):
            missing += 1
            continue
        scores.update(temporal_scores({name: values}, onset=window, **policy))
    ranks = sorted(scores, key=lambda name: (-scores[name][0], scores[name][1], name))
    return ranks, {"unusable_indicators": missing, "candidate_indicators": len(indicators)}


def run(root, output, manifest_sha256, policy):
    # Bound dimensions before allocating the validation series.
    if (type(policy["window"]) is not int or not 3 <= policy["window"] <= 256
            or type(policy["horizon"]) is not int or not 1 <= policy["horizon"] <= 256):
        raise ValueError("invalid ranking window or horizon")
    # Validate the complete policy before any case is scored or output created.
    temporal_scores({"validation": [1.] * (policy["window"] + policy["horizon"])},
                    onset=policy["window"], **policy)
    root = Path(root).resolve()
    manifest = parse_json(read_pinned(confined_file(root, "manifest.json"), manifest_sha256))
    ids = manifest["case_ids"]
    if (manifest["schema_version"] != 1 or not isinstance(ids, list)
            or not 1 <= len(ids) <= MAX_CASES
            or any(not isinstance(cid, str) or not CASE_ID.fullmatch(cid) for cid in ids)
            or len(set(ids)) != len(ids) or manifest["n_cases"] != len(ids)):
        raise ValueError("invalid blind task manifest")
    with Path(output).open("x", encoding="utf-8", newline="\n") as stream:
        for cid in ids:
            started = time.perf_counter()
            evidence = {"manifest_sha256": manifest_sha256, "policy": policy}
            try:
                task = parse_json(read_bounded(confined_file(root, f"cases/{cid}/task.json")))
                if (task["schema_version"] != 1 or task["case_id"] != cid
                        or task["dataset"] != manifest["dataset"] or task["files"]["metrics"] != "metrics.csv"):
                    raise ValueError("case metadata mismatch")
                raw = read_bounded(confined_file(root, f"cases/{cid}/metrics.csv"))
                evidence["metrics_sha256"] = hashlib.sha256(raw).hexdigest()
                ranks, coverage = rank_case(task, raw, policy)
                evidence.update(coverage)
            except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, OverflowError, csv.Error):
                ranks = []
                evidence["state"] = "UNUSABLE_CASE"
            else:
                evidence["state"] = "RANKED" if ranks else "ABSTAINED"
            line = {"case_id": cid, "ranks": ranks, "model": "opsblaze-temporal",
                    "reasoning": json.dumps(evidence, sort_keys=True, allow_nan=False),
                    "usage": {"wall_time_s": time.perf_counter() - started}}
            stream.write(json.dumps(line, allow_nan=False) + "\n")
            stream.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", required=True)
    for name in ("window", "horizon", "persistence"):
        parser.add_argument("--" + name, type=int, required=True)
    for name in ("threshold", "relative-floor", "floor"):
        parser.add_argument("--" + name, type=float, required=True)
    args = parser.parse_args()
    policy = {key: getattr(args, key) for key in
              ("window", "horizon", "persistence", "threshold", "relative_floor", "floor")}
    run(args.tasks, args.output, args.manifest_sha256, policy)


if __name__ == "__main__":
    main()
