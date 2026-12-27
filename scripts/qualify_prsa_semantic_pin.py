"""Compare a fixed held PRSA forecast semantically without treating CPU timings as predictions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROWS = 15_444


def seal(path: Path, expected_semantic: str) -> dict:
    limit = 20_000_000
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("forecast exceeds byte bound")
    h = hashlib.sha256()
    n = 0
    for line in data.splitlines():
        r = json.loads(line)
        for field in ("incumbent_cpu_seconds", "candidate_cpu_seconds"):
            if field not in r or not isinstance(r[field], (int, float)):
                raise ValueError("missing run-time metadata")
            del r[field]
        h.update(
            json.dumps(
                r, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
            + b"\n"
        )
        n += 1
    if n != ROWS or h.hexdigest() != expected_semantic:
        raise ValueError("different rows, ordering, or forecast values")
    return {
        "rows": n,
        "raw_sha256": hashlib.sha256(data).hexdigest(),
        "semantic_sha256": h.hexdigest(),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("predictions", type=Path)
    p.add_argument("semantic_pin")
    a = p.parse_args()
    print(json.dumps(seal(a.predictions, a.semantic_pin), sort_keys=True))
