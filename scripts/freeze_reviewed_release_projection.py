"""Freeze just the actually selected public chronological release metadata, never raw articles or binaries."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import timedelta
from pathlib import Path

from scripts.prepare_advisory_role_cohort import stamp
from scripts.prepare_release_chronology import MONTHS, REV, norm


def projected(repo, timeline):
    b = timeline.read_bytes()
    doc = json.loads(b)
    selected = {k: set() for k in doc["packages"]}
    if doc["advisory_repository_commit"] != REV:
        raise ValueError("publisher revision mismatch")
    for m in MONTHS:
        for path in (repo / "advisories/github-reviewed/2025" / m).glob("*/*.json"):
            record = json.loads(path.read_bytes())
            pub = stamp(record["published"])
            if record.get("withdrawn"):
                continue
            for name in {
                norm(a["package"]["name"])
                for a in record.get("affected", [])
                if a["package"]["ecosystem"] == "PyPI"
            }:
                item = doc["packages"][name]
                if item["status"] != "ok":
                    continue
                vs = [
                    (stamp(r["first_upload"]), r["v"], r["artifact_sha256"])
                    for r in item["versions"]
                ]
                earlier = [x for x in vs if pub - timedelta(days=180) <= x[0] <= pub]
                later = [x for x in vs if pub < x[0] <= pub + timedelta(days=180)]
                if earlier:
                    selected[name].add(max(earlier)[1:])
                if later:
                    selected[name].add(min(later)[1:])
    for name, info in doc["packages"].items():
        if info["status"] == "ok":
            info["versions"] = [
                r
                for r in info["versions"]
                if (r["v"], r["artifact_sha256"]) in selected[name]
            ]
    doc["original_complete_timeline_sha256"] = hashlib.sha256(b).hexdigest()
    doc["projection"] = (
        "Only actual publisher versions selected in +/-180-day windows by the predetermined release chronology. Full package metadata can be fetched separately for freshness/supply evidence, but live listings can change. No advisory description, exploit or user inventory is in this file."
    )
    return doc


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("repo", type=Path)
    p.add_argument("timeline", type=Path)
    a = p.parse_args()
    print(
        json.dumps(projected(a.repo, a.timeline), sort_keys=True, separators=(",", ":"))
    )
