"""Make a publisher-bound development-only PRSA projection without extracting held records."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

ARCHIVE = "b04da438b2f331ac0ffd45aebdfec0d20d2367feb5f6948c4b1f7ce1191e33c4"
INNER = "PRSA2017_Data_20130301-20170228.zip"
GROUP = "omega-xiv-w4-prsa-v1:"
STATION = re.compile(r"(?:[^/]+/)?PRSA_Data_([A-Za-z]+)_20130301-20170228\.csv$")
EXPECTED = 26


def sha(data):
    return hashlib.sha256(data).hexdigest()


def origins(year):
    first = datetime(year, 3, 1)
    return [first + timedelta(days=7 * j, hours=6 * j % 24) for j in range(EXPECTED)]


def prepare(archive, dest):
    raw = archive.read_bytes()
    if sha(raw) != ARCHIVE:
        raise ValueError("publisher archive changed")
    z = zipfile.ZipFile(io.BytesIO(raw))
    info = z.getinfo(INNER)
    if info.file_size != 7_959_991:
        raise ValueError("unexpected inner member")
    inner = z.read(info)
    records = zipfile.ZipFile(io.BytesIO(inner))
    members = {}
    for item in records.infolist():
        match = STATION.fullmatch(item.filename)
        if match:
            if match[1] in members or not 0 < item.file_size < 10_000_000:
                raise ValueError("invalid station member")
            members[match[1]] = item
    if len(members) != 12:
        raise ValueError("unexpected archive stations")
    order = sorted(members, key=lambda name: sha((GROUP + name).encode()))
    development, held = order[:6], order[6:]
    window = origins(2015)
    start, end = window[0] - timedelta(hours=119), window[-1] + timedelta(hours=6)
    dest.mkdir(exist_ok=True, parents=True)
    receipt = {}
    for station in development:
        blob = records.read(members[station])
        rows = csv.DictReader(io.StringIO(blob.decode("utf-8-sig")))
        target = dest / (station + ".csv")
        stored = 0
        with target.open("x", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows.fieldnames)
            writer.writeheader()
            for row in rows:
                hour = datetime(
                    *(int(row[k]) for k in ("year", "month", "day", "hour"))
                )
                if not start <= hour <= end:
                    continue
                if hour != start + timedelta(hours=stored) or row["station"] != station:
                    raise ValueError("non-chronological or wrong-station publisher row")
                writer.writerow(row)
                stored += 1
        if stored != 1 + (end - start) // timedelta(hours=1):
            raise ValueError("missing source hour")
        receipt[station] = {
            "rows": stored,
            "original_member_sha256": sha(blob),
            "dev_projection_sha256": sha(target.read_bytes()),
        }
    return {
        "doi": "10.24432/C5RK5G",
        "creator": "Song Chen",
        "license": "CC BY 4.0",
        "source": "UCI Machine Learning Repository, Beijing Multi-Site Air Quality, dataset 501",
        "archive_sha256": ARCHIVE,
        "inner_sha256": sha(inner),
        "dev": development,
        "held": held,
        "dev_range_local": [start.isoformat(), end.isoformat()],
        "dev_projection": receipt,
        "held_measurement_rows_exported": 0,
        "separation": "Station split from archive filenames alone; no held CSV opened by development projection. Held station 2016 forecast output will be frozen by W6 before future truth scoring. Local UTC+08.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("dev_destination", type=Path)
    a = p.parse_args()
    print(json.dumps(prepare(a.source, a.dev_destination), sort_keys=True, indent=2))
