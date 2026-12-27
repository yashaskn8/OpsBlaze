"""CPU-only assignment benchmark: local verified DEV files, no root-cause records."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from array import array
from pathlib import Path
from time import process_time_ns

from scripts.incident_windows import IncidentWindowIndex
from scripts.replay_observed_trace_rca import DATES, MANIFEST, verified
from scripts.run_titan_omega_xi_openrca import PRE_S, POST_S


def profile(root: Path, catalogue: Path, system: str) -> dict:
    manifest = json.loads(MANIFEST.read_text())
    catalog_bytes = catalogue.read_bytes()
    if hashlib.sha256(catalog_bytes).hexdigest() != manifest["catalogue_sha256"]:
        raise ValueError("catalogue identity mismatch")
    cases = [r for r in json.loads(catalog_bytes) if r["system"] == system.lower()]
    windows = [(r["inject_time"]-PRE_S, r["inject_time"], r["inject_time"]+POST_S) for r in cases]
    date = DATES[system]
    src = f"{system}/telemetry/{date}/metric/metric_container.csv"
    p = root / (system + "_" + date) / "metric_container.csv"
    source_digest = verified(p, manifest["files"][src])
    ts = array("d")
    with p.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            t = float(row["timestamp"])
            ts.append(t / 1000 if system == "Telecom" and t > 1e12 else t)
    index = IncidentWindowIndex(windows)
    def run(indexed):
        counts = [[0, 0] for _ in windows]
        begin = process_time_ns()
        for t in ts:
            for i, (start, onset, stop) in index.matches(t) if indexed else enumerate(windows):
                if start <= t <= stop:
                    counts[i][int(t >= onset)] += 1
        elapsed = (process_time_ns() - begin) / 1e9
        return counts, elapsed
    counts = None
    timings = {"direct": [], "index": []}
    for indexed in (False, True, True, False):
        got, seconds = run(indexed)
        if counts is not None and counts != got:
            raise RuntimeError("case-by-window population mismatch")
        counts = got
        timings["index" if indexed else "direct"].append(seconds)
    return {"system": system, "source_sha256": source_digest, "catalogue_sha256": manifest["catalogue_sha256"],
            "rows": len(ts), "pre_post_counts": counts, "cpu_seconds": timings,
            "scope": "assignment loop only; CSV I/O, parsing, extraction and inference excluded"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = [profile(args.root, args.catalogue, system) for system in DATES]
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, sort_keys=True, allow_nan=False)
        output.write("\n")
