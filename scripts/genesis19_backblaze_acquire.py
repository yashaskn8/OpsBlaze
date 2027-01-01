"""Acquire only declared source members. Verify exact HTTP 206 range, ZIP crc and count; cache each day individually."""

import io, json, time, struct, hashlib, urllib.request, concurrent.futures
from pathlib import Path
import pyarrow as pa, pyarrow.compute as pc, pyarrow.csv as csv, pyarrow.parquet as pq
from scripts.genesis17_backblaze_ingest import KEEP_SMART

BASE = None
SPLITS = {
    "train": (1, 1, 1, 20),
    "dev": (1, 3, 18, 31),
    "cal": (2, 5, 1, 14),
    "exposed": (3, 8, 18, 31),
    "final": (4, 11, 17, 30),
}


def hashfile(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def http(url, offset, count):
    for i in range(3):
        try:
            req = urllib.request.Request(
                url, headers={"Range": f"bytes={offset}-{offset + count - 1}"}
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                cr = r.headers.get("Content-Range", "")
                pre, total = cr.split("/")
                if r.status != 206 or pre != f"bytes {offset}-{offset + count - 1}":
                    raise ValueError((r.status, cr))
                b = r.read(count + 1)
                if len(b) != count:
                    raise ValueError("byte length")
                return b, int(total)
        except Exception:
            if i == 2:
                raise
            time.sleep(1 + i)


def members(url):
    _, n = http(url, 0, 16)
    t = min(n, 65536)
    b, _ = http(url, n - t, t)
    e = b.rfind(b"PK\x05\x06")
    if e < 0:
        raise ValueError("zip eocd")
    _, _, _, _, _, sz, off, _ = struct.unpack_from("<IHHHHIIH", b, e)
    cd, _ = http(url, off, sz)
    pos = 0
    out = {}
    while cd[pos : pos + 4] == b"PK\x01\x02":
        method = struct.unpack_from("<H", cd, pos + 10)[0]
        checksum, csize, usize = struct.unpack_from("<III", cd, pos + 16)
        fl, xl, cl = struct.unpack_from("<HHH", cd, pos + 28)
        lo = struct.unpack_from("<I", cd, pos + 42)[0]
        name = cd[pos + 46 : pos + 46 + fl].decode()
        if (
            not name.startswith("__MACOSX/")
            and not name.startswith(".")
            and name.endswith(".csv")
        ):
            if method != 8 or csize > 64 << 20 or usize > 300 << 20:
                raise ValueError("unexpected archive member size or encoding")
            key = Path(name).name
            if key in out:
                raise ValueError("duplicate daily member")
            out[key] = (name, checksum, csize, usize, lo)
        pos += 46 + fl + xl + cl
    return out


def day(data):
    url, date, item = data
    name, crc, cs, us, off = item
    out = BASE / (date + ".parquet")
    mf = BASE / (date + ".json")
    if out.exists() and mf.exists():
        prior = json.loads(mf.read_text())
        if (
            prior["url"] == url
            and prior["member"] == name
            and prior["zip_crc32"] == crc
            and prior["parquet_sha256"] == hashfile(out)
        ):
            return
        raise ValueError("existing cache fingerprint differs; preserving original")
    header, _ = http(url, off, 30)
    fl, xl = struct.unpack_from("<HH", header, 26)
    start = off + 30 + fl + xl
    comp, _ = http(url, start, cs)
    comp_digest = hashlib.sha256(comp).hexdigest()
    # One streaming raw-deflate reader, no persistent uncompressed CSV and bounded buffers
    import zipfile

    reader = zipfile.ZipExtFile(io.BytesIO(comp), "r", _zipinfo(name, cs, us, crc))
    picks = ["date", "serial_number", "model", "capacity_bytes", "failure", *KEEP_SMART]
    cv = csv.ConvertOptions(
        include_columns=picks,
        include_missing_columns=True,
        column_types={
            k: (pa.string() if k in picks[:3] else pa.int64()) for k in picks
        },
    )
    batches = csv.open_csv(
        reader,
        read_options=csv.ReadOptions(use_threads=False, block_size=2 << 20),
        convert_options=cv,
    )
    tmp = out.with_suffix(".part")
    w = None
    total = 0
    failures = 0
    try:
        for b in batches:
            if not pc.all(pc.equal(b.column("date"), date)).as_py():
                raise ValueError("date mismatch")
            d = {k: b.column(k) for k in picks[:3]}
            d["capacity_gb"] = pc.cast(
                pc.if_else(
                    pc.greater(b.column("capacity_bytes"), 0),
                    pc.divide(b.column("capacity_bytes"), 10**9),
                    -1,
                ),
                pa.int32(),
            )
            d["failure"] = pc.cast(b.column("failure"), pa.int8())
            for k in KEEP_SMART:
                d[k] = pc.fill_null(b.column(k), -1)
            tbl = pa.table(d)
            total += len(tbl)
            failures += pc.sum(tbl["failure"]).as_py()
            if w is None:
                w = pq.ParquetWriter(tmp, tbl.schema, compression="zstd")
            w.write_table(tbl)
    finally:
        if w:
            w.close()
    tmp.replace(out)
    digest = hashfile(out)
    mf.write_text(
        json.dumps(
            dict(
                url=url,
                member=name,
                compressed_sha256=comp_digest,
                zip_crc32=crc,
                compressed_bytes=cs,
                rows=total,
                failures=failures,
                parquet_sha256=digest,
            ),
            sort_keys=True,
        )
    )
    print(date, total, flush=True)


def _zipinfo(name, cs, us, crc):
    import zipfile

    i = zipfile.ZipInfo(name)
    i.compress_type = 8
    i.compress_size = cs
    i.file_size = us
    i.CRC = crc
    i.flag_bits = 0
    return i


def main():
    import argparse

    global BASE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily-cache", required=True, type=Path)
    parser.add_argument(
        "--split", action="append", required=True, choices=tuple(SPLITS)
    )
    parser.add_argument(
        "--frozen-receipt",
        type=Path,
        help="Required before fetching the designated chronological test",
    )
    parser.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=2)
    args = parser.parse_args()
    if "final" in args.split:
        if args.frozen_receipt is None or not args.frozen_receipt.is_file():
            raise ValueError(
                "refusing final acquisition before a frozen calibration receipt"
            )
        freeze = json.loads(args.frozen_receipt.read_text())
        if (
            not freeze.get("model")
            or not freeze.get("cuts")
            or freeze.get("final") != "2025-11-17..30"
        ):
            raise ValueError(
                "freeze lacks candidate, thresholds or final date agreement"
            )
    BASE = args.daily_cache
    BASE.mkdir(parents=True, exist_ok=True)
    grouped = {}
    for split in args.split:
        q, m, lo, hi = SPLITS[split]
        grouped.setdefault(q, []).extend(
            [f"2025-{m:02}-{d:02}" for d in range(lo, hi + 1)]
        )
    jobs = []
    for q, dates in grouped.items():
        url = f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_2025.zip"
        sm = members(url)
        jobs.extend((url, date, sm[date + ".csv"]) for date in dates)
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        for _ in ex.map(day, jobs):
            pass


if __name__ == "__main__":
    main()
