"""Audit cached Telecom trace support. Do not guess mappings for external data sources."""

from __future__ import annotations

import csv
import json
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from scripts.genesis13_enterprise import (
    HISTORY,
    chunks,
    file_hash,
    pinned_json,
    seconds,
)
from scripts.genesis18_enterprise import OLD, RAW
from scripts.genesis18_enterprise_rcaeval import OUT


def run():
    start = time.perf_counter()
    records = OLD / "Telecom/record.csv"
    history = pinned_json(
        HISTORY, "7cd7c7b62c2f26db9c1b9dce9fba36b3a6834adb348ac866451e1df246a5104d"
    )
    if file_hash(records) != history["provenance"]["files"]["Telecom/record.csv"]:
        raise ValueError("unexpected roster")
    byday = defaultdict(list)
    with records.open(encoding="utf8") as fh:
        for row in csv.DictReader(fh):
            t = seconds(row["timestamp"])
            byday[
                datetime.fromtimestamp(t + 28800, tz=UTC).strftime("%Y_%m_%d")
            ].append((t, row["level"], row["component"]))
    meta = pinned_json(
        RAW / "manifest.json",
        "bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8",
    )
    meta.update(
        pinned_json(
            Path(".venv/g14/telecom_extra_traces.json"),
            "e274e7cc38b5e8f3d2968278cc7ecf0193a181d897d2fba03e0b983b35b6f145",
        )
    )
    coverage = defaultdict(Counter)
    total = 0
    for day, roster in byday.items():
        rel = f"Telecom/telemetry/{day}/trace/trace_span.csv"
        bins = defaultdict(Counter)
        for records, names in chunks(RAW, rel, meta[rel]):
            if names[1] != "startTime" or names[7] != "cmdb_id":
                raise ValueError("unrecognized span format")
            for row in records:
                if len(row) != len(names):
                    continue
                stamp = seconds(row[1])
                total += 1
                bins[int(stamp)][row[7]] += 1
        for t, level, entity in roster:
            pre = sum(
                counts[entity]
                for stamp, counts in bins.items()
                if t - 1800 <= stamp < t
            )
            post = sum(
                counts[entity]
                for stamp, counts in bins.items()
                if t <= stamp <= t + 600
            )
            coverage[level].update(
                n=1, any=int(pre + post > 0), phase_support=int(min(pre, post) >= 5)
            )
    return {
        "records": total,
        "coverage": coverage,
        "partitions": len(byday),
        "seconds": round(time.perf_counter() - start, 2),
        "unit": "incident. Exact CMDB identity at sampled one-second bins. 5 records each phase for phase support.",
        "exposure": "EXPOSED_REGRESSION_ONLY",
    }


if __name__ == "__main__":
    result = run()
    print(result)
    (OUT / "enterprise_trace_coverage.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf8"
    )
