"""Checksum-bound read-only projection of public Hotel node/inventory evidence."""

import hashlib
import json
import sys
import tarfile
from pathlib import Path

from scripts.genesis18_hotel_archive import SHA, SIZE
from scripts.genesis21_hotel_topology import load_roster


def project(source, dest):
    if source.stat().st_size != SIZE:
        raise ValueError("wrong source size")
    with source.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA:
            raise ValueError("wrong archive digest")
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ValueError("choose an empty directory")
    r = {}
    expanded = 0
    with tarfile.open(source, mode="r|gz", bufsize=1024**2) as a:
        for item in a:
            expanded += max(0, item.size)
            if expanded > 256 * 1024**3:
                raise ValueError("expansion budget")
            p = item.name.split("/")
            if not item.isfile() or len(p) != 3 or p[0] != "windows":
                continue
            _, folder, name = p
            if "_settle-" in folder or "_training-" in folder:
                continue
            kind = (
                "placement"
                if name == "placement.json"
                else "node"
                if name.endswith("_node_metrics.csv")
                else None
            )
            if kind is None:
                continue
            if not 0 < item.size <= 32 * 1024**2:
                raise ValueError("oversize selected source")
            row = r.setdefault(folder, {"alias": len(r)})
            if len(r) > 222 or kind in row:
                raise ValueError("unexpected source window")
            data = a.extractfile(item).read(item.size)
            if len(data) != item.size:
                raise ValueError("truncated source")
            # Cache locally under safe opaque aliases. This is raw benchmark source
            # (not a public build artifact). Inference separately strips metadata.
            (dest / f"{row['alias']}.{kind}").write_bytes(data)
            row[kind] = hashlib.sha256(data).hexdigest()
    (dest / "roster.json").write_text(json.dumps(r, sort_keys=True))
    load_roster(dest)


if __name__ == "__main__":
    project(*[Path(a) for a in sys.argv[1:]])
