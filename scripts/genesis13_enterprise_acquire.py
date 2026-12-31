"""Fetch fixed-size public samples from the pinned OpenRCA mirror. No archive extraction."""

from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

from scripts.genesis12_openrca_ingest import HF_API, HF_RAW, _get_bytes

REV = "7a29a7c3600cc07b7760a6c5097d36ac8573f039"
DAYS = {
    "Bank": ("2021_03_04", "2021_03_06", "2021_03_07", "2021_03_09", "2021_03_10"),
    "Telecom": ("2020_04_11", "2020_05_22", "2020_05_23", "2020_05_24", "2020_05_25"),
}


def ranges(size):
    if size < 64 * 1024**2 or size > 6_000_000_000:
        raise ValueError("unexpected source size")
    for i in range(32):
        start = size * i // 32
        yield start, start + 2 * 1024**2 - 1


def validate_range(header, length, start, end, size):
    if header != f"bytes {start}-{end}/{size}" or length != end - start + 1:
        raise ValueError("invalid or truncated source range")


def fetch(cache, rel, size, offset, end, oid):
    dest = cache / (f"{rel}.{offset}" if end is not None else rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "OpsBlaze-Research/1.0"}
    limit = size
    if end is not None:
        headers["Range"] = f"bytes={offset}-{end}"
        limit = end - offset + 1
    sidecar = dest.with_suffix(dest.suffix + ".sha256")
    if dest.is_file() and sidecar.is_file() and dest.stat().st_size == limit:
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        if sidecar.read_text() == digest:
            return digest
    req = Request(f"{HF_RAW.removesuffix('main')}{REV}/{rel}", headers=headers)
    with urlopen(req, timeout=75) as response:
        data = response.read(limit + 1)
        if end is not None:
            validate_range(
                response.headers.get("Content-Range"), len(data), offset, end, size
            )
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != limit or (end is None and oid and oid != digest):
        raise ValueError("file size or SHA-256 mismatch")
    dest.write_bytes(data)
    sidecar.write_text(digest)
    return digest


def acquire(cache: Path, *, subsequent=False):
    cache.mkdir(parents=True, exist_ok=True)
    manifest = {}
    started = time.monotonic()

    def source(job):
        domain, day, modality = job
        folder = f"{domain}/telemetry/{day}/{modality}"
        rows = json.loads(
            _get_bytes(
                f"{HF_API.removesuffix('main')}{REV}/{folder}", max_bytes=200_000
            )
        )
        if not 0 < len(rows) <= 8:
            raise ValueError("unexpected source count")
        for row in rows:
            rel, size = row["path"], row["size"]
            if not re.fullmatch(re.escape(folder) + r"/[A-Za-z_]+\.csv", rel):
                raise ValueError("unexpected CSV path")
            oid = row.get("lfs", {}).get("oid")
            if modality == "metric" and not 0 < size <= 120_000_000:
                raise ValueError("metric size bound")
            parts = [(0, None)] if modality == "metric" else ranges(size)
            hashes = {}
            for offset, end in parts:
                for attempt in range(3):
                    try:
                        hashes[offset] = fetch(cache, rel, size, offset, end, oid)
                        break
                    except (OSError, ValueError):
                        if attempt == 2:
                            raise
                        time.sleep(2**attempt)
            manifest[rel] = {"bytes": size, "source_lfs_sha256": oid, "parts": hashes}
        print(folder, round(time.monotonic() - started, 1), flush=True)

    jobs = [
        (domain, day, mod)
        for domain, days in DAYS.items()
        for day in days
        for mod in ("trace", "log", "metric")
        if (mod != "log" or domain == "Bank") and (mod != "metric" or day in days[3:])
    ]
    if subsequent:
        # Every remaining incident day in the two published record tables.
        jobs = [("Bank", f"2021_03_{d:02}", "metric") for d in (12, 23, 24, 25)]
        jobs += [("Telecom", f"2020_05_{d:02}", "metric") for d in range(26, 32)]
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(source, jobs))
    (cache / ("subsequent.json" if subsequent else "manifest.json")).write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    )


if __name__ == "__main__":
    import sys

    acquire(Path(sys.argv[1]), subsequent="--subsequent" in sys.argv[2:])
