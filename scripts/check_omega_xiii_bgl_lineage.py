"""Check field alignment of the public LogHub sample and derived full log archive without exposing rows."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from aggregate_omega_xiii_full_bgl import SHARDS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("shard_dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    expected = Counter()
    with args.csv.open() as file:
        for r in csv.DictReader(file):
            expected[
                (
                    int(r["Timestamp"]),
                    r["Node"],
                    r["Level"],
                    r["Component"],
                    r["Content"],
                    r["Label"],
                )
            ] += 1
    stamps = pa.array(sorted({k[0] for k in expected}), type=pa.int64())
    remaining = expected.copy()
    for name, sha in SHARDS.items():
        path = args.shard_dir / name
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                raise ValueError("parquet hash mismatch")
        for batch in pq.ParquetFile(path).iter_batches(
            columns=["timestamp", "node", "level", "component", "content", "label"],
            batch_size=32768,
            use_threads=False,
        ):
            picked = batch.filter(pc.is_in(batch.column(0), value_set=stamps))
            for row in zip(*[x.to_pylist() for x in picked.columns], strict=True):
                if remaining.get(row, 0) > 0:
                    remaining[row] -= 1
    source_hash = hashlib.sha256(args.csv.read_bytes()).hexdigest()
    out = {
        "public_sample_sha256": source_hash,
        "parquet_shard_sha256": list(SHARDS.values()),
        "sample_rows": expected.total(),
        "sample_unique_tuples": len(expected),
        "matched_rows_allowing_multiplicity": expected.total() - remaining.total(),
        "unmatched_rows": remaining.total(),
        "key_fields": ["timestamp", "node", "level", "component", "content", "label"],
        "scope": "Local academic provenance check only. No raw data or per-row locations exported. Exact tuple overlap does not prove equivalent chronology, splits or license rights; do not call either independent of the other.",
        "promotion_eligible": False,
    }
    args.output.write_text(json.dumps(out, indent=2) + "\n")
    print(out["matched_rows_allowing_multiplicity"], "/", out["sample_rows"], "matched")


if __name__ == "__main__":
    main()
