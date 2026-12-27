"""Offline cutoff-preserving projection of the two immutable UCI archives (CC BY 4.0).

Data attribution: J. Hogue, Metro Interstate Traffic Volume, doi:10.24432/C5X60B;
L. Candanedo, Appliances Energy Prediction, doi:10.24432/C5VC8G.
Inputs must be named traffic.zip and appliances.zip. No exogenous columns exported.
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

SPECS = {
    "traffic": (
        "b99aeabcbd6cc86f642da3a79d90883425798f58abd3b3302da2fa19dda73768",
        "Metro_Interstate_Traffic_Volume.csv.gz",
        "date_time",
        ("traffic_volume",),
        3600,
        2,
        ("2016-01-01", "2016-04-01"),
        ("2018-01-01", "2018-04-01"),
    ),
    "appliances": (
        "2fccf354445d886e7917620b0195db1f3e3e34d5a067a93b844694a4c561255a",
        "energydata_complete.csv",
        "date",
        ("Appliances", "lights", "T1", "RH_1"),
        600,
        1,
        ("2016-02-01", "2016-03-01"),
        ("2016-05-01", "2016-05-26"),
    ),
}


def flatten(rows):
    vals = {
        float(x)
        for x in rows
        if x is not None and x.strip() and math.isfinite(float(x))
    }
    return next(iter(vals)) if len(vals) == 1 else None


def projected(source, split):
    history, truth, manifest = [], [], {}
    for ds, (
        sha,
        name,
        time_key,
        channels,
        seconds,
        period,
        dev,
        held,
    ) in SPECS.items():
        payload = (source / (ds + ".zip")).read_bytes()
        if hashlib.sha256(payload).hexdigest() != sha:
            raise ValueError(f"{ds}: archive identity mismatch")
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            if (
                archive.namelist() != [name]
                or archive.getinfo(name).file_size > 15_000_000
            ):
                raise ValueError("unexpected member")
            member = archive.read(name)
        raw = gzip.decompress(member) if name.endswith(".gz") else member
        if len(raw) > 20_000_000:
            raise ValueError("unrecognized CSV size")
        begin, end = map(datetime.fromisoformat, dev if split == "dev" else held)
        step = timedelta(seconds=seconds)
        earliest = begin - 359 * step
        slots = {}
        rows = 0
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            rows += 1
            t = datetime.fromisoformat(row[time_key])
            if earliest <= t < end:
                slots.setdefault(t, []).append(tuple(row[c] for c in channels))
        tab = {
            t: tuple(flatten(x[i] for x in rr) for i in range(len(channels)))
            for t, rr in slots.items()
        }
        nulls = (None,) * len(channels)
        origins = []
        for j in range(200):
            origin = begin + timedelta(days=j * period, hours=(6 * j) % 24)
            if origin + 6 * step >= end:
                break
            origins.append(origin)
            for i, c in enumerate(channels):
                key = {"dataset": ds, "origin": origin.isoformat(), "channel": c}
                history.append(
                    dict(
                        key,
                        history=[
                            tab.get(origin - (359 - k) * step, nulls)[i]
                            for k in range(360)
                        ],
                    )
                )
                for h in (1, 3, 6):
                    truth.append(
                        dict(key, h=h, actual=tab.get(origin + h * step, nulls)[i])
                    )
        if not origins or len(origins) != len(set(origins)):
            raise ValueError("origin roster invalid")
        manifest[ds] = {
            "archive_sha256": sha,
            "member_sha256": hashlib.sha256(member).hexdigest(),
            "csv_sha256": hashlib.sha256(raw).hexdigest(),
            "rows": rows,
            "origins": len(origins),
            "channels": len(channels),
            "first_origin": origins[0].isoformat(),
            "last_origin": origins[-1].isoformat(),
        }
    if len(history) * 3 != len(truth):
        raise ValueError("unmatched cohort")
    return history, truth, manifest


def dump(data):
    return "".join(
        json.dumps(x, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"
        for x in data
    ).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("split", choices=("dev", "held"))
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    h, t, m = projected(args.source, args.split)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, data in (("history", h), ("truth", t)):
        output = args.out / f"{args.split}_{name}.jsonl"
        binary = dump(data)
        with output.open("xb") as f:
            f.write(binary)
        m[name] = {"n": len(data), "sha256": hashlib.sha256(binary).hexdigest()}
    print(json.dumps(m, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
