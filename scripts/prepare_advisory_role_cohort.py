"""Project only public version metadata for offline applicability study; no probes."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.prepare_release_chronology import MONTHS, REV, norm

LOCKS = ("requirements-runtime.lock", "requirements-titan-linux.lock")


def dh(raw):
    return hashlib.sha256(raw).hexdigest()


def stamp(x):
    return datetime.fromisoformat(x).astimezone(UTC)


def lock_entries(path):
    s = path.read_text()
    matches = list(
        re.finditer(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)[^\n]*$", s, flags=re.MULTILINE)
    )
    rows = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(s)
        h = re.search(r"--hash=sha256:([a-f0-9]{64})", s[m.end() : end])
        if not h:
            raise ValueError("unbound lock artifact")
        rows.append((m[1], m[2], h[1]))
    return rows


def project(ranges):
    parsed = []
    for r in ranges:
        if r.get("type") != "ECOSYSTEM":
            return None
        opened = None
        for event in r["events"]:
            if len(event) != 1:
                return None
            k, v = next(iter(event.items()))
            if k == "introduced" and opened is None:
                opened = v
            elif k in ("fixed", "last_affected") and opened is not None:
                parsed.append(
                    {
                        "introduced": opened,
                        "fixed": v if k == "fixed" else None,
                        "last_affected": v if k == "last_affected" else None,
                    }
                )
                opened = None
            else:
                return None
        if opened is not None:
            parsed.append({"introduced": opened, "fixed": None, "last_affected": None})
    return parsed


def build(repo, source, timeline, folder):
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    if commit != REV:
        raise ValueError("wrong public source")
    if (
        subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "HEAD^{tree}"], text=True
        ).strip()
        != "8ae2ef6b67f0f53e9a0403f76e1057eb0d27244a"
    ):
        raise ValueError("wrong lock population")
    releases = json.loads(timeline.read_bytes())["packages"]
    locks = {k: lock_entries(source / k) for k in LOCKS}
    root = repo / "advisories/github-reviewed/2025"
    cats = {"locked": [], "historical": []}
    ledger = {}
    counts = Counter()
    for mo in MONTHS:
        for f in sorted((root / mo).glob("*/*.json")):
            raw = f.read_bytes()
            a = json.loads(raw)
            pub = stamp(a["published"])
            counts["all_reviewed"] += 1
            packages = {}
            for affected in a.get("affected", []):
                p = affected.get("package", {})
                if p.get("ecosystem") == "PyPI":
                    packages.setdefault(norm(p["name"]), []).append(affected)
            for name, records in packages.items():
                counts["pypi_advisory_packages"] += 1
                if a.get("withdrawn"):
                    counts["withdrawn"] += 1
                    continue
                rr = [r for part in records for r in part.get("ranges", [])]
                vers = sorted({v for part in records for v in part.get("versions", [])})
                intervals = project(rr)
                if intervals is None or (not intervals and not vers):
                    counts["unrepresentable_source"] += 1
                    continue
                base = {
                    "advisory_id": a["id"],
                    "source_feed": "osv",
                    "ecosystem": "pypi",
                    "package": records[0]["package"]["name"],
                    "affected_versions": vers,
                    "pypi_ranges": intervals,
                    "fixed_version": None,
                    "severity_score": 0.0,
                    "known_exploited": False,
                    "published_at": pub.isoformat(),
                    "source_digest": dh(raw),
                }
                opts = []
                for lock, items in locks.items():
                    opts.extend(
                        ("locked", lock, n, v, h, datetime(2026, 12, 27, tzinfo=UTC))
                        for n, v, h in items
                        if norm(n) == name
                    )
                info = releases.get(name, {})
                if info.get("status") == "ok":
                    vals = [
                        (stamp(r["first_upload"]), r["v"], r["artifact_sha256"])
                        for r in info["versions"]
                    ]
                    near = {
                        "prior": [
                            x for x in vals if pub - timedelta(days=180) <= x[0] <= pub
                        ],
                        "after": [
                            x for x in vals if pub < x[0] <= pub + timedelta(days=180)
                        ],
                    }
                    for side, xs in near.items():
                        if not xs:
                            counts["no_release_" + side] += 1
                            continue
                        t, v, h = max(xs) if side == "prior" else min(xs)
                        opts.append(("historical", side, name, v, h, max(t, pub)))
                else:
                    counts["public_release_metadata_unavailable"] += 1
                for kind, snapshot, pkg, ver, artifact, cut in opts:
                    identity = [kind, snapshot, a["id"], name, ver]
                    cid = dh(json.dumps(identity, separators=(",", ":")).encode())
                    if cid in ledger:
                        raise ValueError("duplicate associated case")
                    cats[kind].append(
                        {
                            "case_id": cid,
                            "package": pkg,
                            "version": ver,
                            "artifact_sha256": artifact,
                            "advisory": base,
                            "cutoff": cut.isoformat(),
                        }
                    )
                    ledger[cid] = {
                        "kind": kind,
                        "snapshot": snapshot,
                        "source_file": str(f.relative_to(repo)),
                        "source_sha256": dh(raw),
                        "pkg": name,
                        "version": ver,
                        "raw_ranges": rr,
                        "raw_explicit": vers,
                    }
    if counts["all_reviewed"] != 800:
        raise ValueError("calendar population changed")
    folder.mkdir(exist_ok=True, parents=True)
    for kind, cases in cats.items():
        with (folder / (kind + ".json")).open("x") as out:
            json.dump(
                {"schema": "opsblaze-role-advisory-v1", "cases": cases},
                out,
                sort_keys=True,
                separators=(",", ":"),
            )
    with (folder / "ledger.json").open("x") as out:
        json.dump(ledger, out, sort_keys=True, separators=(",", ":"))
    return {
        "counts": dict(counts),
        "arm_inputs": {
            k: {"n": len(v), "sha256": dh((folder / (k + ".json")).read_bytes())}
            for k, v in cats.items()
        },
        "public_timeline_sha256": dh(timeline.read_bytes()),
        "locks": {
            k: {"entries": len(v), "sha256": dh((source / k).read_bytes())}
            for k, v in locks.items()
        },
        "metadata_note": "Severity 0 and false known-exploited are neutral study fields; no severity, exploitation, deployment, or field detection claims. Artifact hash identifies a real allowed published file, not a production installation.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    [p.add_argument(x, type=Path) for x in ("repo", "source", "timeline", "output")]
    a = p.parse_args()
    print(
        json.dumps(
            build(a.repo, a.source, a.timeline, a.output), indent=2, sort_keys=True
        )
    )
