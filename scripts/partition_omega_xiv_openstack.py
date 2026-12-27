"""Produce duplicate-safe partitions *without* opening any outcome file."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

REV = "df5824e0433848436c390aa8c4c57099ec2ae0a2"
WORKLOADS = ("DEPL", "NET", "STO")


def source_counts(root: Path, workload: str) -> np.ndarray:
    if workload not in WORKLOADS:
        raise ValueError("unknown workload")
    rel = f"{workload}/SEQ.tsv"
    p = root / rel
    if not p.is_file() or p.is_symlink() or p.stat().st_size > 80_000_000:
        raise ValueError("invalid or oversized source")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], timeout=30)
    if git("rev-parse", f"{REV}:{rel}") != git("hash-object", "--no-filters", rel):
        raise ValueError("unverified count matrix")
    with p.open(encoding="utf-8") as stream:
        header = stream.readline(65_537).strip().split("\t")
        if not 2 <= len(header) <= 4096 or any(not k for k in header) or len(set(header)) != len(header):
            raise ValueError("invalid publisher event vocabulary")
        raw = np.loadtxt(stream, dtype=float, ndmin=2)
    if raw.shape[1] != len(header):
        raise ValueError("event vocabulary and data columns disagree")
    if (raw.ndim != 2 or not 2 <= raw.shape[1] <= 4096 or not 5 <= len(raw) <= 50_000
            or raw.size > 10_000_000 or not np.isfinite(raw).all()
            or np.any(raw < 0) or np.any(raw > 2**31) or np.any(raw != np.floor(raw))):
        raise ValueError("expected bounded integer event counts")
    return np.ascontiguousarray(raw, dtype="<i8")


def partition(workload: str, x: np.ndarray):
    if workload not in WORKLOADS or x.ndim != 2 or x.dtype != np.dtype("<i8"):
        raise ValueError("invalid canonical event matrix")
    prefix = b"opsblaze-os-events-v1\x00" + workload.encode() + b"\x00"
    rows = []
    for i, row in enumerate(x):
        digest = hashlib.sha256(prefix + row.tobytes(order="C")).digest()
        bucket = int.from_bytes(digest[:8], "big") % 5
        split = "fit" if bucket < 3 else "cal" if bucket == 3 else "test"
        rows.append(dict(row=i, group=digest.hex(), split=split))
    return rows


def run(source: Path, target: Path) -> None:
    groups = {w: partition(w, source_counts(source, w)) for w in WORKLOADS}
    report = dict(publisher_revision=REV, workloads=groups)
    with target.open("x") as out:
        json.dump(report, out, sort_keys=True, separators=(",", ":"))
    print("partition SHA256", hashlib.sha256(target.read_bytes()).hexdigest())
    for w, rows in groups.items():
        print(w, len(rows), len({r["group"] for r in rows}),
              {s: sum(r["split"] == s for r in rows) for s in ("fit", "cal", "test")})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("new_partition", type=Path)
    args = p.parse_args()
    run(args.source, args.new_partition)
