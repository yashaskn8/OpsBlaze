"""Collect public release-upload chronology only for reviewed public PyPI advisory names.

Never contact package indexes using private inventory. Never download release artifacts.
Only digests, upload times and version text are retained. No product code is installed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MONTHS = ("02", "05", "08")
REV = "73565a8da3077644e48f7d4cfb2d0ba4f3aa7212"


def norm(x):
    return re.sub(r"[-._]+", "-", x).lower()


def run(repo, destination):
    import subprocess

    if (
        subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
        != REV
    ):
        raise ValueError("unexpected public publisher")
    root = repo / "advisories/github-reviewed/2025"
    files = [f for m in MONTHS for f in sorted((root / m).glob("*/*.json"))]
    if len(files) != 800:
        raise ValueError("incomplete predeclared public calendar cohorts")
    allpkgs = set()
    for f in files:
        a = json.loads(f.read_bytes())
        for v in a.get("affected", []):
            p = v.get("package", {})
            if p.get("ecosystem") == "PyPI":
                allpkgs.add(norm(p["name"]))
    destination.mkdir(exist_ok=True, parents=True)

    def fetch(name):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,180}", name):
            return name, {"status": "invalid public name"}
        for attempt in range(3):
            try:
                req = Request(
                    f"https://pypi.org/pypi/{name}/json",
                    headers={
                        "User-Agent": "OpsBlaze-Offline-Archive-Evaluation/1.0 (public metadata; no artifact requests)"
                    },
                )
                with urlopen(req, timeout=45) as h:
                    if not h.geturl().startswith("https://pypi.org/"):
                        raise ValueError("untrusted redirect")
                    raw = h.read(24_000_001)
                if len(raw) > 24_000_000:
                    raise ValueError("public metadata exceeds bound")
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
