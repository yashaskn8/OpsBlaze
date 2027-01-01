"""Read just the bounded metric tables from a checksum-pinned public tar stream."""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

CACHE = Path(os.environ.get("LOCALAPPDATA", ".venv")) / "OpsBlazeCache" / "hotel"
REV = "b6eeb17ed24a2927472f44514d5400c37cfc52f0"
SOURCE = f"https://huggingface.co/datasets/poeely/Deathstar_RCA/resolve/{REV}/hotel_t_500_rca_stable_full/Archive.tar.gz"
SIZE = 3577802041
SHA = "3c36d251668ac851d78bc4d0105f66772c8b6f998c204036c72bdd4436c73cd0"


def acquire():
    CACHE.mkdir(parents=True, exist_ok=True)
    dest = CACHE / "archive.tar.gz"
    if dest.is_file():
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != SHA:
                raise ValueError("hotel archive changed")
        return dest
    path = CACHE / "archive.partial"
    for attempt in range(5):
        offset = path.stat().st_size if path.exists() else 0
        if offset == SIZE:
            break
        req = Request(
            SOURCE,
            headers={
                "Range": f"bytes={offset}-",
                "User-Agent": "OpsBlaze-Research/1.0",
            },
        )
        try:
            with urlopen(req, timeout=90) as r:
                if r.status == 206:
                    if (
                        r.headers.get("Content-Range")
                        != f"bytes {offset}-{SIZE - 1}/{SIZE}"
                    ):
                        raise ValueError("unexpected range")
                elif offset or r.status != 200:
                    raise ValueError("invalid archive response")
                with path.open("ab") as f:
                    while offset < SIZE:
                        block = r.read(min(4 * 1024**2, SIZE - offset))
                        if not block:
                            raise OSError("truncated archive")
                        f.write(block)
                        offset += len(block)
                        if offset // (4 * 1024**2) % 100 == 0:
                            print(offset, "bytes", flush=True)
        except OSError:
            if attempt == 4:
                raise
            time.sleep(2**attempt)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA:
            raise ValueError("archive checksum mismatch")
    path.rename(dest)
    return dest


def project(path):
    # Never extract archive paths. Use synthetic numeric aliases under the cache.
    roster = {}
    with tarfile.open(path, mode="r|gz", bufsize=2**20) as archive:
        for item in archive:
            parts = item.name.split("/")
            if not item.isfile() or len(parts) < 3 or parts[-3] != "windows":
                continue
            folder, name = parts[-2:]
            if "_settle-" in folder or "_training-" in folder:
                continue
            if name == "fault.json":
                kind = "labels"
            elif name.endswith("_satellite_metrics.csv"):
                kind = "cgroup"
            elif name.endswith("_pod_metrics.csv"):
                kind = "metrics"
            else:
                continue
            if not 0 < item.size <= 32 * 1024**2:
                raise ValueError("unexpected member size")
            entry = roster.setdefault(folder, {"alias": len(roster)})
            if len(roster) > 425 or kind in entry:
                raise ValueError("unexpected window")
            data = archive.extractfile(item).read(item.size)
            (CACHE / f"{entry['alias']}.{kind}").write_bytes(data)
            entry[kind] = hashlib.sha256(data).hexdigest()
    (CACHE / "roster.json").write_text(json.dumps(roster, sort_keys=True))
    return len(roster)


if __name__ == "__main__":
    print(project(acquire()), "windows")
