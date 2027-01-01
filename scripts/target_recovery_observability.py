"""Post-score observability audit for the three-day recorded-failure endpoint.

Read failing devices only after evaluation. No scores, ranks or training
data are produced. Counts apply to first recorded failures within each
serial/model epoch and are conditional on this finite observation window.
"""

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from scripts.genesis19_backblaze_acquire import hashfile


def summarize(histories, *, days, boundary):
    """One chronological sequence of (day, model, failure, raw188) per serial."""
    if not 0 <= boundary < days or days < 4:
        raise ValueError("invalid observation window")
    counts = Counter(
        dict.fromkeys(
            (
                "events",
                "eligible",
                "late_only",
                "no_observation_last3",
                "first_record_failure",
                "adjacent",
                "changed",
                "erased",
                "recent_change",
                "recent_erasure",
            ),
            0,
        )
    )
    for sequence in histories:
        previous, epoch = -1, None
        for day, model, failed, value in sequence:
            if (
                not previous < day < days
                or not model
                or failed not in (0, 1)
                or type(value) is not int
                or not -1 <= value < 2**63
            ):
                raise ValueError("invalid device history")
            previous = day
            if epoch != model:
                past = {}
                epoch = model
                ended = False
            if ended:
                continue
            if not failed:
                past[day] = value
                continue
            ended = True
            if day < boundary:
                continue
            counts["events"] += 1
            recent = [t for t in past if day - t <= 3]
            origins = [t for t in recent if t < days - 3]
            if not origins:
                reason = "no_observation_last3" if past else "first_record_failure"
                counts["late_only" if recent else reason] += 1
                continue
            counts["eligible"] += 1
            # Deduplicate evidence across all eligible origins for this event.
            found = set()
            for t in origins:
                for end in range(t, t - 14, -1):
                    a, b = past.get(end - 1, -1), past[end]
                    if min(a, b) < 0:
                        break
                    found.add("adjacent")
                    if a == b:
                        continue
                    found.add("recent_change")
                    if end == t:
                        found.add("changed")
                    if np.float32(a) == np.float32(b):
                        found.add("recent_erasure")
                        if end == t:
                            found.add("erased")
            counts.update(found)
    return counts


def audit(folder, first, days, boundary):
    """Read locally projected, hash-checked daily Backblaze members."""
    failed = set()
    paths = []
    for i in range(days):
        day = (first + timedelta(days=i)).isoformat()
        path = folder / (day + ".parquet")
        meta = json.loads(path.with_suffix(".json").read_text())
        if hashfile(path) != meta["parquet_sha256"] or Path(meta["member"]).stem != day:
            raise ValueError("source receipt mismatch")
        t = pq.ParquetFile(path).read(
            columns=["date", "serial_number", "model", "failure"], use_threads=False
        )
        if (
            not len(t)
            or len(t) != meta["rows"]
            or any(c.null_count for c in t.columns)
            or not pc.all(pc.equal(t["date"], day)).as_py()
            or not pc.all(pc.is_in(t["failure"], value_set=pa.array([0, 1]))).as_py()
            or pc.sum(t["failure"]).as_py() != meta["failures"]
            or pc.count_distinct(t["serial_number"]).as_py() != len(t)
        ):
            raise ValueError("invalid daily source")
        failed.update(
            pc.filter(t["serial_number"], pc.equal(t["failure"], 1)).to_pylist()
        )
        paths.append((path, meta["parquet_sha256"]))
    selected = pa.array(sorted(failed), type=pa.string())
    histories = defaultdict(list)
    for i, (path, digest) in enumerate(paths):
        if hashfile(path) != digest:
            raise ValueError("changed daily source")
        t = pq.ParquetFile(path).read(
            columns=["serial_number", "model", "failure", "smart_188_raw"],
            use_threads=False,
        )
        if t["smart_188_raw"].type != pa.int64():
            raise ValueError("signed int64 SMART188 required")
        for row in t.filter(
            pc.is_in(t["serial_number"], value_set=selected)
        ).to_pylist():
            histories[row["serial_number"]].append(
                (i, row["model"], row["failure"], row["smart_188_raw"])
            )
    return summarize(histories.values(), days=days, boundary=boundary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("first", type=date.fromisoformat)
    cli.add_argument("days", type=int)
    cli.add_argument("boundary", type=int, help="First target day index, zero based")
    print(json.dumps(audit(**vars(cli.parse_args())), sort_keys=True))
