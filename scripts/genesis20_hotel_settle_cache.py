"""Project cgroup counters only; never extract archive paths."""

import hashlib
import json
import sys
import tarfile
from pathlib import Path

from scripts.genesis18_hotel_archive import SHA, SIZE


def read_roster(cache):
    """Check all 200 window-to-cgroup identities, regardless of safe alias order."""
    r = json.loads((cache / "roster.json").read_text())
    if (
        len(r) != 200
        or any(type(e.get("alias")) is not int for e in r.values())
        or {e["alias"] for e in r.values()} != set(range(200))
    ):
        raise ValueError("invalid numeric settle aliases")
    identities = json.dumps(
        {n: e["cgroup"] for n, e in r.items()}, sort_keys=True, separators=(",", ":")
    ).encode()
    if (
        hashlib.sha256(identities).hexdigest()
        != "ea2710b9331f6de5c96d6d40444ef16f2c5bf780a9f5e0a589691de5c6e304b7"
    ):
        raise ValueError("settle cgroup roster mismatch")
    return r


def project(source, dest):
    if source.stat().st_size != SIZE:
        raise ValueError("unexpected source size")
    with source.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA:
            raise ValueError("source does not match the published archive")
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ValueError("choose an empty output directory")
    roster = {}
    with tarfile.open(source, mode="r|gz", bufsize=1024**2) as stream:
        for m in stream:
            parts = m.name.split("/")
            if (
                not m.isfile()
                or len(parts) != 3
                or parts[0] != "windows"
                or "_settle-" not in parts[1]
                or not parts[2].endswith("_satellite_metrics.csv")
            ):
                continue
            if (
                not 0 < m.size <= 32 * 1024**2
                or parts[1] in roster
                or len(roster) >= 200
            ):
                raise ValueError("unexpected settle telemetry")
            buf = stream.extractfile(m).read(m.size)
            if len(buf) != m.size:
                raise ValueError("short member")
            a = len(roster)
            (dest / f"{a}.cgroup").write_bytes(buf)
            roster[parts[1]] = {"alias": a, "cgroup": hashlib.sha256(buf).hexdigest()}
    if len(roster) != 200:
        raise ValueError("incomplete settle archive")
    (dest / "roster.json").write_text(json.dumps(roster, sort_keys=True))


if __name__ == "__main__":
    project(Path(sys.argv[1]), Path(sys.argv[2]))
