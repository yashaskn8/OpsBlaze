"""Prepare fixed-region, chronological published normalized workload; no absolute VM inference."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(source, readme, revision, output):
    d = pd.read_csv(source)
    if list(d.columns) != ["USAGE_HOUR", "REGION_NUM", "INSTANCE_TYPE", "NORM_USAGE"]:
        raise ValueError("publisher schema mismatch")
    d["USAGE_HOUR"] = pd.to_datetime(d["USAGE_HOUR"], format="%Y-%m-%d %H:%M:%S.%f")
    if (
        not d["USAGE_HOUR"].notna().all()
        or not (d["USAGE_HOUR"].dt.floor("h") == d["USAGE_HOUR"]).all()
        or d.duplicated(["USAGE_HOUR", "REGION_NUM", "INSTANCE_TYPE"]).any()
    ):
        raise ValueError("invalid hour or duplicate tuple")
    if (
        not d["REGION_NUM"].isin([1, 2, 3, 4]).all()
        or not d["INSTANCE_TYPE"].str.fullmatch("[A-Z]+").all()
        or not d["NORM_USAGE"].between(0, 1000).all()
        or not np.equal(d["NORM_USAGE"], d["NORM_USAGE"].astype(np.int64)).all()
    ):
        raise ValueError("unexpected normalized count or key")
    r = d[d["REGION_NUM"] == 1]
    by = r.groupby("USAGE_HOUR")["NORM_USAGE"].sum()
    cnt = r.groupby("USAGE_HOUR")["INSTANCE_TYPE"].nunique()
    grid = pd.date_range("2021-02-01", "2022-05-01", inclusive="left", freq="h")
    s = by.reindex(grid)
    t = cnt.reindex(grid)
    dev = int((pd.Timestamp("2021-08-01") - grid[0]).total_seconds() / 3600)
    cal = int((pd.Timestamp("2021-11-01") - grid[0]).total_seconds() / 3600)
    series = [None if pd.isna(v) else int(v) for v in s]
    data = {
        "series": series,
        "period": 24,
        "stride": 6,
        "lower": 0,
        "dev_end": dev,
        "calibration_end": cal,
        "score_start": cal,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "held-full.json").write_text(
        json.dumps(data, separators=(",", ":")) + "\n"
    )
    devdata = {
        **data,
        "series": series[:dev],
        "calibration_end": dev,
        "score_start": dev,
    }
    (output / "dev-only.json").write_text(
        json.dumps(devdata, separators=(",", ":")) + "\n"
    )
    o = {
        "source": "https://github.com/Snowflake-Labs/shavedice-dataset",
        "source_commit": revision,
        "data_license": "CC BY 4.0 copyright Snowflake Inc 2025",
        "archive_bytes": source.stat().st_size,
        "archive_sha256": sha(source),
        "publisher_readme_sha256": sha(readme),
        "source_rows": len(d),
        "distinct_regions": sorted(d["REGION_NUM"].unique().tolist()),
        "source_first_hour": str(d["USAGE_HOUR"].min()),
        "source_last_hour": str(d["USAGE_HOUR"].max()),
        "duplicate_tuple_rows": 0,
        "scope": "Region 1 preselected; sum of reported hourly normalized VM-type counts (provider per-region full archive max=1000, rounding; not absolute VM totals or purely causally normalized raw telemetry). No new whole-history scaling or inference of absent types as zeros. Missing entire hour null. Source timestamps naive, no timezone asserted. Fixed DEV first six months, CAL next three, held next six.",
        "grid_slots": len(grid),
        "slots_by_split": [dev, cal - dev, len(grid) - cal],
        "observed_by_split": [
            sum(x is not None for x in series[:dev]),
            sum(x is not None for x in series[dev:cal]),
            sum(x is not None for x in series[cal:]),
        ],
        "reported_type_count_range_per_hour": [int(t.min()), int(t.max())],
        "dev_sha256": sha(output / "dev-only.json"),
        "prepared_sha256": sha(output / "held-full.json"),
    }
    (output / "provenance.json").write_text(
        json.dumps(o, sort_keys=True, indent=2) + "\n"
    )
    return o


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("readme", type=Path)
    p.add_argument("revision")
    p.add_argument("output", type=Path)
    a = p.parse_args()
    print(json.dumps(prepare(a.source, a.readme, a.revision, a.output), sort_keys=True))
