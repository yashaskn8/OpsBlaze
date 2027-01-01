"""Memory-bounded HTTP Range Backblaze Q1 2025 SMART precursor ingestor (outside OneDrive).

Downloads ONLY the 6.5 KB ZIP central directory plus 34 selected contiguous daily CSV members
(`2025-01-01..2025-01-20` chronological train + `2025-03-18..2025-03-31` fresh chronological holdout)
via HTTP 206 Range requests, streaming raw deflate decompression in memory straight into a compact
Parquet table (`%LOCALAPPDATA%/OpsBlazeCache/backblaze/q1_2025_smart.parquet`) with SHA-256 manifest.
Zero CSVs persisted, zero OneDrive storage, zero synthetic data.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import struct
import time
import urllib.request
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

URL = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q1_2025.zip"
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", ".venv/cache")) / "OpsBlazeCache" / "backblaze"
KEEP_SMART = (
    "smart_5_raw",
    "smart_9_raw",
    "smart_12_raw",
    "smart_187_raw",
    "smart_188_raw",
    "smart_192_raw",
    "smart_193_raw",
    "smart_194_raw",
    "smart_197_raw",
    "smart_198_raw",
    "smart_199_raw",
)
TRAIN_DAYS = tuple(f"2025-01-{d:02d}" for d in range(1, 21))
TEST_DAYS = tuple(f"2025-03-{d:02d}" for d in range(18, 32))


def _range_get(url: str, start: int, end: int, *, timeout: int = 90) -> bytes:
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status not in (200, 206):
            raise RuntimeError(f"unexpected HTTP status {resp.status}")
        return resp.read()


def _list_zip_members(url: str) -> list[dict[str, Any]]:
    head = urllib.request.Request(url, headers={"Range": "bytes=0-15"})
    with urllib.request.urlopen(head, timeout=30) as resp:
        cr = resp.headers.get("Content-Range", "")
        total = int(cr.split("/")[-1])
    tail_sz = min(65536, total)
    tail = _range_get(url, total - tail_sz, total - 1, timeout=30)
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise RuntimeError("ZIP EOCD not found")
    # <I H H H H I I H -> sig, disk, cd_disk, disk_entries, total_entries, cd_size, cd_off, comment_len
    _, _, _, _, _, cd_size, cd_off, _ = struct.unpack_from("<IHHHHIIH", tail, eocd)
    cd = _range_get(url, cd_off, cd_off + cd_size - 1, timeout=30)
    pos = 0
    members: list[dict[str, Any]] = []
    while pos + 46 <= len(cd) and cd[pos : pos + 4] == b"PK\x01\x02":
        # Central directory header offsets from pos:
        # 10: method(H), 20: comp_sz(I), 24: uncomp_sz(I), 28: fn_len(H), 30: ex_len(H), 32: cm_len(H), 42: lh_off(I)
        method = struct.unpack_from("<H", cd, pos + 10)[0]
        comp_sz, uncomp_sz = struct.unpack_from("<II", cd, pos + 20)
        fn_len, ex_len, cm_len = struct.unpack_from("<HHH", cd, pos + 28)
        lh_off = struct.unpack_from("<I", cd, pos + 42)[0]
        name = cd[pos + 46 : pos + 46 + fn_len].decode("utf-8", "replace")
        members.append({
            "name": name, "method": method, "comp_sz": comp_sz,
            "uncomp_sz": uncomp_sz, "lh_off": lh_off,
        })
        pos += 46 + fn_len + ex_len + cm_len
    return members


# Decimal accepts some malformed underscore placements that float rejected.
# Keep the ordinary finite numeric source grammar before exact conversion.
_DECIMAL_NUMBER = re.compile(
    r"[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)"
    r"(?:[eE][+-]?\d(?:_?\d)*)?\Z"
)


def _parse_int_or_neg1(val: str) -> int:
    """Preserve exact signed-64 source integers; missing/invalid stays -1."""
    if not isinstance(val, str) or not val:
        return -1
    lower, upper = -(1 << 63), (1 << 63) - 1
    try:
        value = int(val)
    except ValueError:
        # Historical CSVs may express exact integers with decimal/exponent
        # notation. Do not round-trip through binary floating point or
        # truncate a nonintegral measurement.
        if _DECIMAL_NUMBER.fullmatch(val.strip()) is None:
            return -1
        try:
            number = Decimal(val)
        except InvalidOperation:
            return -1
        if (not number.is_finite() or not lower <= number <= upper
                or number != number.to_integral_value()):
            return -1
        value = int(number)
    return value if lower <= value <= upper else -1


def _stream_member_to_table(url: str, m: dict[str, Any]) -> tuple[pa.Table, str, int]:
    # Read local header to skip variable filename/extra field cleanly.
    lh = _range_get(url, m["lh_off"], m["lh_off"] + 29, timeout=30)
    if lh[:4] != b"PK\x03\x04":
        raise RuntimeError(f"bad local header for {m['name']}")
    fn_len, ex_len = struct.unpack_from("<HH", lh, 26)
    data_start = m["lh_off"] + 30 + fn_len + ex_len
    comp = _range_get(url, data_start, data_start + m["comp_sz"] - 1, timeout=180)
    comp_sha = hashlib.sha256(comp).hexdigest()[:16]
    if m["method"] == 8:
        raw = zlib.decompress(comp, -15)
    elif m["method"] == 0:
        raw = comp
    else:
        raise RuntimeError(f"unsupported zip method {m['method']}")

    cols: dict[str, list[Any]] = {
        "date": [], "serial_number": [], "model": [], "capacity_gb": [], "failure": [],
        **{c: [] for c in KEEP_SMART},
    }
    reader = csv.reader(io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace"))
    header = next(reader)
    idx = {h: i for i, h in enumerate(header)}
    i_date = idx["date"]
    i_sn = idx["serial_number"]
    i_mod = idx["model"]
    i_cap = idx["capacity_bytes"]
    i_fail = idx["failure"]
    s_idxs = [(c, idx.get(c, -1)) for c in KEEP_SMART]
    n_fail = 0
    for row in reader:
        if len(row) <= i_fail:
            continue
        fl = 1 if row[i_fail] == "1" else 0
        n_fail += fl
        cols["date"].append(row[i_date])
        cols["serial_number"].append(row[i_sn])
        cols["model"].append(row[i_mod])
        cap = _parse_int_or_neg1(row[i_cap])
        cols["capacity_gb"].append(int(cap // 1_000_000_000) if cap > 0 else -1)
        cols["failure"].append(fl)
        for c, ci in s_idxs:
            cols[c].append(_parse_int_or_neg1(row[ci]) if (0 <= ci < len(row)) else -1)

    schema = pa.schema([
        ("date", pa.string()),
        ("serial_number", pa.string()),
        ("model", pa.string()),
        ("capacity_gb", pa.int32()),
        ("failure", pa.int8()),
        *[(c, pa.int64()) for c in KEEP_SMART],
    ])
    return pa.table(cols, schema=schema), comp_sha, n_fail


def main() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_pq = CACHE_DIR / "q1_2025_smart.parquet"
    manifest_p = CACHE_DIR / "manifest.json"
    if out_pq.exists() and manifest_p.exists():
        print("ALREADY_CACHED:", out_pq, out_pq.stat().st_size, "bytes")
        return

    t0 = time.perf_counter()
    members = _list_zip_members(URL)
    target_days = set(TRAIN_DAYS) | set(TEST_DAYS)
    selected = [m for m in members if any(d in m["name"] for d in target_days)]
    selected.sort(key=lambda m: m["name"])
    print(f"Selected {len(selected)} members (~{sum(m['comp_sz'] for m in selected)/1048576:.1f} MB compressed)", flush=True)

    writer: pq.ParquetWriter | None = None
    day_stats: list[dict[str, Any]] = []
    tot_rows = 0
    tot_fails = 0
    try:
        for i, m in enumerate(selected):
            tbl, csha, nf = _stream_member_to_table(URL, m)
            if writer is None:
                writer = pq.ParquetWriter(out_pq, tbl.schema, compression="zstd")
            writer.write_table(tbl)
            tot_rows += tbl.num_rows
            tot_fails += nf
            day_stats.append({"member": m["name"], "rows": tbl.num_rows, "failures": nf, "comp_bytes": m["comp_sz"], "comp_sha16": csha})
            if (i + 1) % 5 == 0 or i + 1 == len(selected):
                print(f"  [{i+1:2d}/{len(selected)}] {m['name']} rows={tbl.num_rows} fails={nf} cum_rows={tot_rows} cum_fails={tot_fails}", flush=True)
    finally:
        if writer is not None:
            writer.close()

    pq_sha = hashlib.sha256(out_pq.read_bytes()).hexdigest()
    manifest = {
        "source_url": URL,
        "license_note": "Backblaze Drive Stats public research dataset (attribution required, raw CSVs not redistributed in git).",
        "train_days": list(TRAIN_DAYS),
        "test_days": list(TEST_DAYS),
        "total_rows": tot_rows,
        "total_failures": tot_fails,
        "parquet_bytes": out_pq.stat().st_size,
        "parquet_sha256": pq_sha,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "days": day_stats,
    }
    manifest_p.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"DONE {out_pq} ({out_pq.stat().st_size/1048576:.2f} MB) rows={tot_rows} fails={tot_fails} in {manifest['elapsed_s']}s", flush=True)


if __name__ == "__main__":
    main()
