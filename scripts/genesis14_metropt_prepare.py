"""Pure-Python/NumPy chronological preparation of UCI MetroPT-3 (naturally occurring failures).

Zero pandas dependency. Streams `MetroPT3(AirCompressor).csv` directly from `.venv/g14/metropt3.zip`
into 5-minute bins with strict schema validation and zero failure-label exposure during binning.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

SENSORS = (
    "TP2", "TP3", "H1", "DV_pressure", "Reservoirs", "Oil_temperature", "Motor_current",
    "COMP", "DV_eletric", "Towers", "MPG", "LPS", "Pressure_switch", "Oil_level", "Caudal_impulses",
)
# Official documented MetroPT-3 air-compressor failure intervals (UCI #791, Davari et al. 2021):
# Strictly used ONLY by the scorer, NEVER by feature construction or training prior to event end!
OFFICIAL_FAILURES = (
    ("2020-04-18 00:00:00", "2020-04-18 23:59:59", "air_leak_clients"),
    ("2020-05-29 23:30:00", "2020-05-30 06:00:00", "air_leak_clients"),
    ("2020-06-05 10:00:00", "2020-06-07 14:30:00", "air_leak_clients"),
    ("2020-07-15 14:30:00", "2020-07-15 19:00:00", "air_leak_clients"),
)


def _ts_epoch(s: str) -> int:
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp())


def prepare(archive: Path = Path(".venv/g14/metropt3.zip"), out_npz: Path = Path(".venv/g14/metropt3_5m.npz")) -> dict[str, object]:
    with archive.open("rb") as f:
        arch_sha = hashlib.file_digest(f, "sha256").hexdigest()
    sums: dict[int, np.ndarray] = {}
    cnts: dict[int, np.ndarray] = {}
    maxs: dict[int, np.ndarray] = {}
    rows = 0
    prev_min = ""
    base_min = 0
    with zipfile.ZipFile(archive) as zf:
        with zf.open("MetroPT3(AirCompressor).csv") as fh:
            reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8"))
            hdr = next(reader)
            if hdr != ["", "timestamp", *SENSORS]:
                raise ValueError(f"unexpected MetroPT3 header: {hdr}")
            # Fast inline timestamp parse for fixed YYYY-MM-DD HH:MM:SS format.
            for row in reader:
                ts_s = row[1]
                # epoch = seconds since 2020-01-01 using datetime only once per minute-change!
                if rows == 0 or ts_s[:16] != prev_min:
                    prev_min = ts_s[:16]
                    base_min = _ts_epoch(prev_min + ":00")
                t_s = base_min + int(ts_s[17:19])
                b = t_s // 300
                vals = np.fromiter((float(row[i]) for i in range(2, 17)), dtype=float, count=15)
                if b not in sums:
                    sums[b] = np.zeros(15, dtype=float)
                    cnts[b] = np.zeros(15, dtype=np.int64)
                    maxs[b] = np.full(15, -np.inf, dtype=float)
                ok = np.isfinite(vals)
                sums[b] += np.where(ok, vals, 0.0)
                cnts[b] += ok.astype(np.int64)
                maxs[b] = np.where(ok, np.maximum(maxs[b], vals), maxs[b])
                rows += 1
    b_min, b_max = min(sums), max(sums)
    n_bins = b_max - b_min + 1
    mean_grid = np.full((n_bins, 15), np.nan, dtype=float)
    max_grid = np.full((n_bins, 15), np.nan, dtype=float)
    for b, sm in sums.items():
        idx = b - b_min
        c = cnts[b]
        valid = c > 0
        mean_grid[idx, valid] = sm[valid] / c[valid]
        max_grid[idx, valid] = maxs[b][valid]
    ts_bins = (np.arange(b_min, b_max + 1, dtype=np.int64) * 300)
    np.savez_compressed(out_npz, ts=ts_bins, mean=mean_grid, max=max_grid, sensors=np.array(SENSORS))
    meta = {
        "archive_sha256": arch_sha,
        "rows_parsed": rows,
        "n_bins_5m": int(n_bins),
        "observed_bins": int(len(sums)),
        "start_utc_nominal": datetime.fromtimestamp(int(ts_bins[0]), tz=UTC).isoformat(),
        "end_utc_nominal": datetime.fromtimestamp(int(ts_bins[-1]), tz=UTC).isoformat(),
        "sensors": list(SENSORS),
        "failure_intervals_count": len(OFFICIAL_FAILURES),
    }
    out_npz.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


if __name__ == "__main__":
    print(json.dumps(prepare(), indent=2))
