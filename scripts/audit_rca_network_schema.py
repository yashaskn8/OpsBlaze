"""Aggregate raw RCAEval telemetry schema and numeric shape; no case IDs or labels."""
import argparse
import csv
import json
import math
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from statistics import median
from io import TextIOWrapper

NETWORK = re.compile(r"(?:^|[_-])(?:container_network|network|net|tcp|packet|packets)[_-]", re.I)
PACKET_SIGNAL = re.compile(r"packet|drop|loss|retrans|error", re.I)
METRIC_WORDS = set("container network net tcp packet packets rx tx receive transmit received transmitted"
                   " dropped drop loss lost retransmit retransmissions errors error total count rate bytes per second"
                   " interface ingress egress in out ratio".split())


def summarize(raw, services):
    reader = csv.reader(raw)
    header = next(reader, [])
    parts = {}
    for i, column in enumerate(header):
        match = NETWORK.search(column)
        if not match or not PACKET_SIGNAL.search(column):
            continue
        words = re.split(r"[_-]+", column[match.start():].lower().lstrip("_-"))
        known = []
        for word in words:
            if word not in METRIC_WORDS:
                break
            known.append(word)
        parts[i] = "unmapped:" + "_".join(known)
        for svc in sorted(services, key=len, reverse=True):
            if column.startswith((svc + "_", svc + "-")):
                suffix = column[len(svc) + 1:]
                if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", suffix):
                    parts[i] = suffix
                    break
    counters = {i: Counter() for i in parts}
    previous = {}
    time_col = header.index("time") if header.count("time") == 1 else None
    steps = []
    prior_stamp = None
    for row in reader:
        if len(row) != len(header):
            continue
        if time_col is not None:
            try:
                stamp = float(row[time_col])
                if math.isfinite(stamp):
                    if prior_stamp is not None and stamp > prior_stamp:
                        steps.append(stamp - prior_stamp)
                    prior_stamp = stamp
            except ValueError:
                pass
        for i, counts in counters.items():
            try:
                v = float(row[i])
            except ValueError:
                continue
            if not math.isfinite(v):
                continue
            counts["valid_samples"] += 1
            counts["nonzero_samples"] += v != 0
            counts["fractional_samples"] += not v.is_integer()
            counts["negative_samples"] += v < 0
            if i in previous:
                counts["rises"] += v > previous[i]
                counts["falls"] += v < previous[i]
            previous[i] = v
    out = defaultdict(Counter)
    for i, name in parts.items():
        out[name]["columns"] += 1
        out[name]["varying_columns"] += bool(counters[i]["rises"] or counters[i]["falls"])
        out[name].update(counters[i])
    return out, median(steps) if steps else None


def audit(path):
    aggregate = defaultdict(Counter)
    n = 0
    steps = Counter()
    with zipfile.ZipFile(path) as archive:
        members = set(archive.namelist())
        for name in sorted(members):
            if PurePosixPath(name).name != "data.csv":
                continue
            simplified = str(PurePosixPath(name).with_name("simple_data.csv"))
            if simplified not in members:
                continue
            with archive.open(simplified) as stream:
                header = next(csv.reader(TextIOWrapper(stream, encoding="utf-8-sig")), [])
            services = {column.split("_", 1)[0] for column in header if "_" in column}
            with archive.open(name) as stream:
                families, step = summarize(TextIOWrapper(stream, encoding="utf-8-sig"), services)
            n += 1
            steps[str(step)] += 1
            for family, counts in families.items():
                aggregate[family].update(counts)
                aggregate[family]["cases"] += 1
    return {"cases": n, "median_positive_time_step_by_case": dict(steps), "families": dict(aggregate)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--expected", type=int, default=125)
    args = parser.parse_args()
    result = audit(args.archive)
    if result["cases"] != args.expected:
        raise SystemExit("Unexpected archive case coverage")
    print(json.dumps(result, indent=2, sort_keys=True))
