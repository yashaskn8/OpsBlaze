"""Stream the pinned research corpus into local five-minute observations; never publish raw logs."""

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.telemetry_intelligence import sanitize_log_line

SHARDS = {
    "train-00000-of-00002.parquet": "d4d09771c98b9d0e6d7aade32aaec67ad032b0c7ca0669f2ce0f717715e2633a",
    "train-00001-of-00002.parquet": "d36c5e685fe321b7101d3e50c59cdbfff1d4e1e1df991ad4ba64e315d48bf415",
}


@dataclass
class Bucket:
    lines: int = 0
    anomaly: bool = False
    templates: Counter = field(default_factory=Counter)
    subsystems: Counter = field(default_factory=Counter)
    components: Counter = field(default_factory=Counter)
    levels: Counter = field(default_factory=Counter)
    nodes: set = field(default_factory=set)


@lru_cache(maxsize=32768)
def observe(level, component, message):
    return f"{level[:32]} {component[:64]} {sanitize_log_line(message[:4096])}"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("shard_dir", type=Path)
    p.add_argument("local_cache", type=Path)
    args = p.parse_args()
    buckets, keys = {}, set()
    paths = [args.shard_dir / name for name in SHARDS]
    for path in paths:
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != SHARDS[path.name]:
                raise ValueError(f"unexpected input bytes for {path.name}")
        for batch in pq.ParquetFile(path).iter_batches(
            columns=["timestamp"], batch_size=65536, use_threads=False
        ):
            keys.update(np.unique(batch.column(0).to_numpy() // 300).tolist())
    ordered = sorted(keys)
    first_validation = ordered[len(ordered) // 2]
    train_counts = Counter()
    columns = [
        "timestamp",
        "type",
        "component",
        "level",
        "content",
        "node",
        "label",
        "anomaly",
    ]
    for path in paths:
        seen = 0
        for batch in pq.ParquetFile(path).iter_batches(
            columns=columns, batch_size=16384, use_threads=False
        ):
            values = [col.to_pylist() for col in batch.columns]
            for stamp, typ, comp, level, msg, node, annotation, anomaly in zip(
                *values, strict=True
            ):
                if anomaly not in (0, 1) or (annotation != "-") != bool(anomaly):
                    raise ValueError(
                        "inconsistent parallel annotations: refusing ambiguous replay"
                    )
                key = int(stamp) // 300
                rec = buckets.get(key)
                if rec is None:
                    buckets[key] = rec = Bucket()
                text = observe(level or "", comp or "", msg or "")
                rec.lines += 1
                rec.anomaly |= bool(anomaly)
                rec.templates[text] += 1
                rec.subsystems[typ] += 1
                rec.components[comp] += 1
                rec.levels[level] += 1
                rec.nodes.add(node)
                if key < first_validation:
                    train_counts[(text, anomaly)] += 1
            seen += batch.num_rows
            if seen % 524288 == 0:
                print(path.name, seen, "rows processed", flush=True)
    with gzip.open(args.local_cache, "wt", compresslevel=1) as out:
        json.dump(
            {
                "schema": 1,
                "buckets": [
                    {
                        "id": k,
                        "lines": r.lines,
                        "label_is_anomaly": r.anomaly,
                        "distinct_nodes_capped": len(r.nodes),
                        "distinct_templates": len(r.templates),
                        "templates": r.templates.most_common(),
                        "subsystems": r.subsystems,
                        "components": r.components,
                        "levels": r.levels,
                    }
                    for k, r in sorted(buckets.items())
                ],
                "dev_line_counts": [
                    [t, y, n] for (t, y), n in sorted(train_counts.items())
                ],
            },
            out,
        )
    print(
        "completed streamed observations",
        len(buckets),
        "windows",
        sum(r.lines for r in buckets.values()),
        "rows",
        flush=True,
    )


if __name__ == "__main__":
    main()
