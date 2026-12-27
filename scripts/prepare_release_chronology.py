"""Collect public release-upload chronology only for reviewed public PyPI advisory names.

Never contact package indexes using private inventory. Never download release artifacts.
Only digests, upload times and version text are retained. No product code is installed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
if __package__:
    from scripts.historical_evidence_io import ADVISORY_BYTES, read_source
else:
    from historical_evidence_io import ADVISORY_BYTES, read_source

MONTHS = ("02", "05", "08")
REV = "73565a8da3077644e48f7d4cfb2d0ba4f3aa7212"


def norm(x):
    return re.sub(r"[-._]+", "-", x).lower()


def public_package_names(repo: Path, revision: str, months: tuple[str, ...], expected: int) -> set[str]:
    """Read only bounded, immutable regular publisher blobs, never checkout contents."""
    git = ["git", "--no-replace-objects", "-C", str(repo)]
    prefix = "advisories/github-reviewed/2025"
    if not months or any(m not in MONTHS for m in months) or not 1 <= expected <= 800:
        raise ValueError("invalid public chronology cohort")
    roster = subprocess.check_output(
        git + ["ls-tree", "-r", "-z", "-l", revision, "--", *(f"{prefix}/{m}" for m in months)],
        timeout=30,
    )
    path_pattern = re.compile(rf"{prefix}/(?:{'|'.join(months)})/[^/]+/[^/]+\.json")
    entries: list[tuple[bytes, int]] = []
    for entry in roster.split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        if path_pattern.fullmatch(path.decode("utf-8")) is None:
            continue
        mode, kind, oid, size = metadata.split()
        if (mode not in (b"100644", b"100755") or kind != b"blob"
                or re.fullmatch(rb"[a-f0-9]{40}", oid) is None
                or not size.isdigit() or not 1 <= int(size) <= ADVISORY_BYTES):
            raise ValueError("invalid or oversized public advisory blob")
        entries.append((oid, int(size)))
    if len(entries) != expected:
        raise ValueError("incomplete predeclared public calendar cohorts")

    names: set[str] = set()
    # Small bounded batches avoid one subprocess per record or loading an
    # entire archive at once. Git's original object hash is verified on the
    # same bytes that are parsed before any request can be made.
    for start in range(0, len(entries), 16):
        batch = entries[start:start + 16]
        raw = subprocess.check_output(
            git + ["cat-file", "--batch"],
            input=b"".join(oid + b"\n" for oid, _ in batch), timeout=30,
        )
        cursor = 0
        for oid, size in batch:
            head = raw.find(b"\n", cursor, cursor + 128)
            if head < 0 or raw[cursor:head].split() != [oid, b"blob", str(size).encode()]:
                raise ValueError("unexpected public advisory blob response")
            first, last = head + 1, head + 1 + size
            payload = raw[first:last]
            if len(payload) != size or raw[last:last + 1] != b"\n":
                raise ValueError("incomplete public advisory blob")
            digest = hashlib.sha1(f"blob {size}\0".encode() + payload, usedforsecurity=False).hexdigest()
            if digest.encode() != oid:
                raise ValueError("public advisory blob hash mismatch")
            cursor = last + 1
            advisory = json.loads(payload)
            for affected in advisory.get("affected", []):
                package = affected.get("package", {})
                if package.get("ecosystem") == "PyPI":
                    names.add(norm(package["name"]))
                    if len(names) > 20_000:
                        raise ValueError("public advisory name population exceeds bound")
        if cursor != len(raw):
            raise ValueError("unexpected trailing public advisory blob data")
    return names


def run(repo, destination):
    if (
        subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=30
        ).strip()
        != REV
    ):
        raise ValueError("unexpected public publisher")
    allpkgs = public_package_names(repo, REV, MONTHS, 800)
    destination.mkdir(exist_ok=True, parents=True)

    def fetch(name):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,180}", name):
            return name, {"status": "invalid public name"}
        for attempt in range(3):
            try:
                raw = read_source(
                    f"https://pypi.org/pypi/{name}/json",
                    agent="OpsBlaze-Offline-Archive-Evaluation/1.0 (public metadata; no artifact requests)",
                    timeout=45, limit=24_000_000,
                )
                doc = json.loads(raw)
                result = []
                for ver, assets in doc["releases"].items():
                    if not isinstance(ver, str) or not 0 < len(ver) < 160:
                        continue
                    valid = [
                        (
                            a.get("upload_time_iso_8601"),
                            a.get("digests", {}).get("sha256"),
                        )
                        for a in assets
                    ]
                    valid = sorted(
                        (t, sha)
                        for t, sha in valid
                        if isinstance(t, str)
                        and isinstance(sha, str)
                        and re.fullmatch(r"[a-f0-9]{64}", sha)
                    )
                    if valid:
                        result.append(
                            {
                                "v": ver,
                                "first_upload": valid[0][0],
                                "artifact_sha256": valid[0][1],
                            }
                        )
                return name, {
                    "status": "ok",
                    "pypi_json_sha256": hashlib.sha256(raw).hexdigest(),
                    "versions": result,
                }
            except HTTPError as e:
                if e.code in (404, 410):
                    return name, {
                        "status": "withdrawn/unavailable package metadata",
                        "http": e.code,
                    }
                msg = type(e).__name__
            except (ValueError, KeyError, OSError, TimeoutError) as e:
                msg = type(e).__name__
            time.sleep(1 + attempt)
        return name, {"status": "metadata retrieval incomplete", "error": msg}

    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for name, data in pool.map(fetch, sorted(allpkgs)):
            results[name] = data
            if len(results) % 20 == 0:
                print(len(results), "/", len(allpkgs), flush=True)
    with (destination / "public_release_timeline.json").open("x") as out:
        json.dump(
            {
                "advisory_repository_commit": REV,
                "months": MONTHS,
                "name_source": "All PyPI package names in all 800 public reviewed files; no owned lockfile input or private names",
                "packages": results,
            },
            out,
            sort_keys=True,
            separators=(",", ":"),
        )
    return {
        k: sum(v["status"] == k for v in results.values())
        for k in sorted({v["status"] for v in results.values()})
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("repo", type=Path)
    p.add_argument("destination", type=Path)
    a = p.parse_args()
    print(run(a.repo, a.destination))
