"""Materialize disjoint hourly history or outcome projections; outcome joins require a decision pin."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from scripts.prepare_prsa_dev import ARCHIVE, INNER, STATION, origins, sha

CHANNELS = (
    "PM2.5",
    "PM10",
    "SO2",
    "NO2",
    "CO",
    "O3",
    "TEMP",
    "PRES",
    "DEWP",
    "RAIN",
    "WSPM",
)
HELD = (
    "Aotizhongxin",
    "Wanshouxigong",
    "Nongzhanguan",
    "Guanyuan",
    "Tiantan",
    "Wanliu",
)


def project(source, dest, mode, predictions=None, pin=None):
    if mode == "truth" and (
        not predictions or not pin or sha(predictions.read_bytes()) != pin
    ):
        raise ValueError("bound decisions required before truth")
    raw = source.read_bytes()
    if sha(raw) != ARCHIVE:
        raise ValueError("source revision changed")
    inner = zipfile.ZipFile(io.BytesIO(raw)).read(INNER)
    if sha(inner) != "d1b9261c54132f04c374f762f1e5e512af19f95c95fd6bfa1e8ac7e927e3b0b8":
        raise ValueError("nested object mismatch")
    archive = zipfile.ZipFile(io.BytesIO(inner))
    windows = origins(2016)
    wanted = {
        o + timedelta(hours=h)
        for o in windows
        for h in (range(-119, 1) if mode == "history" else (1, 3, 6))
    }
    if len(wanted) != 26 * (120 if mode == "history" else 3):
        raise ValueError("overlapping same-phase windows")
    if {o + timedelta(hours=h) for o in windows for h in range(-119, 1)} & {
        o + timedelta(hours=h) for o in windows for h in (1, 3, 6)
    }:
        raise ValueError("an origin history includes the truth of any reserved target")
    n = 0
    with dest.open("x") as out:
        for st in HELD:
            items = [
                x
                for x in archive.infolist()
                if (m := STATION.fullmatch(x.filename)) and m[1] == st
            ]
            if len(items) != 1 or items[0].file_size > 10_000_000:
                raise ValueError("wrong station")
            table = {}
            with archive.open(items[0]) as f:
                for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
                    t = datetime(
                        *(int(row[k]) for k in ("year", "month", "day", "hour"))
                    )
                    if t not in wanted:
                        continue
                    if t in table or row["station"] != st:
                        raise ValueError("duplicated or mixed station")
                    values = {
                        c: None if row[c] == "NA" else float(row[c]) for c in CHANNELS
                    }
                    if not all(v is None or math.isfinite(v) for v in values.values()):
                        raise ValueError("unknown non-finite publisher value")
                    table[t] = values
            if set(table) != wanted:
                raise ValueError("missing source hour (not missing measurement)")
            for o in windows:
                for c in CHANNELS:
                    ident = {"station": st, "origin": o.isoformat(), "channel": c}
                    if mode == "history":
                        rows = [
                            ident
                            | {
                                "history": [
                                    table[o + timedelta(hours=i)][c]
                                    for i in range(-119, 1)
                                ]
                            }
                        ]
                    else:
                        rows = [
                            ident | {"h": h, "actual": table[o + timedelta(hours=h)][c]}
                            for h in (1, 3, 6)
                        ]
                    for r in rows:
                        out.write(
                            json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n"
                        )
                        n += 1
    if n != 6 * 26 * 11 * (1 if mode == "history" else 3):
        raise ValueError("incomplete projection")
    return {
        "rows": n,
        "mode": mode,
        "sha256": sha(dest.read_bytes()),
        "original_archive_sha256": ARCHIVE,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("dest", type=Path)
    p.add_argument("mode", choices=("history", "truth"))
    p.add_argument("--predictions", type=Path)
    p.add_argument("--pin")
    a = p.parse_args()
    print(
        json.dumps(
            project(a.source, a.dest, a.mode, a.predictions, a.pin), sort_keys=True
        )
    )
