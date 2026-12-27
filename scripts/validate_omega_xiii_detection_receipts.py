"""Stream-validate detector receipts without downloading the original private or public inputs."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import re
from pathlib import Path

COLUMNS = ("threshold", "tp", "fp", "tn", "fn", "precision", "recall")


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def inspect_frontier(path: Path, positive: int, negative: int) -> int:
    if (
        not (0 < positive <= 2_000_000 and 0 < negative <= 2_000_000)
        or path.stat().st_size > 16 * 1024**2
    ):
        raise ValueError("invalid frontier budget")
    prev_cut = math.inf
    last_tp = last_fp = 0
    total = 0
    with gzip.open(path, "rt", encoding="ascii", newline="") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError("unexpected frontier schema")
        for row in reader:
            total += 1
            if total > positive + negative + 1:
                raise ValueError("more operating points than observations")
            cut = float(row["threshold"])
            tp, fp, tn, fn = (int(row[k]) for k in ("tp", "fp", "tn", "fn"))
            if (
                not math.isfinite(cut)
                or cut >= prev_cut
                or min(tp, fp, tn, fn) < 0
                or tp + fn != positive
                or fp + tn != negative
                or tp < last_tp
                or fp < last_fp
            ):
                raise ValueError("inconsistent frontier counts or threshold order")
            if total == 1 and (tp or fp):
                raise ValueError("absent no-alert sentinel")
            if total > 1 and tp == last_tp and fp == last_fp:
                raise ValueError("duplicate operating point")
            if not math.isclose(
                float(row["precision"]),
                tp / max(1, tp + fp),
                rel_tol=1e-12,
                abs_tol=1e-15,
            ) or not math.isclose(
                float(row["recall"]), tp / positive, rel_tol=1e-12, abs_tol=1e-15
            ):
                raise ValueError("frontier metric does not match its counts")
            prev_cut, last_tp, last_fp = cut, tp, fp
    if last_tp != positive or last_fp != negative:
        raise ValueError("missing all-alert endpoint")
    return total


def validate(directory: Path) -> dict:
    base = "TITAN_OMEGA_XIII_"
    ref = json.loads((directory / (base + "W1_EVIDENCE.json")).read_text())
    arts = ref["artifacts"]
    if not isinstance(arts, dict) or not 1 <= len(arts) <= 100:
        raise ValueError("invalid receipt count")
    for name, wanted in arts.items():
        if not re.fullmatch(r"[A-Z0-9_]{1,80}", name) or not re.fullmatch(
            r"[a-f0-9]{64}", wanted
        ):
            raise ValueError("invalid receipt identity")
        if digest(directory / f"{base}{name}.json") != wanted:
            raise ValueError(f"{name} digest differs")
    report = json.loads((directory / (base + "NAB_RECOVERY.json")).read_text())
    file = directory / (base + "NAB_PRECISION_RECALL_FRONTIER.csv.gz")
    if (
        digest(file) != report["frontier_sha256"]
        or report["frontier_sha256"] != ref["verification"]["frontier_sha256"]
    ):
        raise ValueError("frontier digest differs")
    b = report["baseline"]
    n = inspect_frontier(file, b["tp"] + b["fn"], b["tn"] + b["fp"])
    if (
        n != report["frontier_row_count"]
        or n != ref["verification"]["exact_frontier_rows"]
    ):
        raise ValueError("frontier row count mismatch")
    return {"reports": len(arts), "frontier_rows": n, "status": "PASS"}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("reports", type=Path)
    args = p.parse_args()
    print(json.dumps(validate(args.reports)))


if __name__ == "__main__":
    main()
