"""Grade unique frozen pytest populations without hiding setup, teardown or order failures."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def assess(directory):
    selection = (directory / "collected.txt").read_bytes()
    expected = json.loads((directory / "collection.json").read_bytes())
    nodes = selection.decode().splitlines()
    if (
        digest(selection) != expected["sha256"]
        or len(nodes) != expected["nodes"]
        or len(set(nodes)) != len(nodes)
    ):
        raise ValueError("invalid selected population")
    events = defaultdict(list)
    for line in (directory / "phases.jsonl").read_text().splitlines():
        if line:
            row = json.loads(line)
            if row["outcome"] not in {"passed", "failed", "skipped"}:
                raise ValueError("unexpected outcome")
            events[row["node"]].append(row)
    if not set(events).issubset(nodes):
        raise ValueError("unregistered node outcome")
    outcomes = {}
    for node in nodes:
        rows = events[node]
        primary = [r for r in rows if not r["subtest"]]
        phases = {(r["when"], r["outcome"]) for r in primary}
        if any(
            r["outcome"] == "failed" and r["when"] in {"setup", "teardown"}
            for r in rows
        ):
            category = "error"
        elif any(r["outcome"] == "failed" for r in rows):
            category = "failed"
        elif any(r["outcome"] == "skipped" for r in rows):
            category = "skipped"
        elif len(primary) == 3 and phases == {
            ("setup", "passed"),
            ("call", "passed"),
            ("teardown", "passed"),
        }:
            category = "passed"
        else:
            category = "incomplete"
        outcomes[node] = {
            "outcome": category,
            "s": round(sum(r["seconds"] for r in primary), 6),
        }
        if category != "passed":
            outcomes[node]["phases"] = sorted([list(p) for p in phases])
    return {
        "collection": expected,
        "counts": dict(Counter(x["outcome"] for x in outcomes.values())),
        "session": json.loads((directory / "session.json").read_text()),
        "raw_phase_sha256": digest((directory / "phases.jsonl").read_bytes()),
        "subtest_reports": sum(r["subtest"] for rows in events.values() for r in rows),
        "nodes": outcomes,
    }


def combine(categories, commit, tree):
    have = set()
    parts = {}
    for name, directory in categories.items():
        part = assess(directory)
        ids = set(part["nodes"])
        if have & ids:
            raise ValueError("test counted in multiple primary categories")
        have |= ids
        parts[name] = part
    totals = Counter()
    for part in parts.values():
        totals.update(part["counts"])
    return {
        "git_commit": commit,
        "git_tree": tree,
        "primary_unique_selected": len(have),
        "primary_outcomes": dict(totals),
        "all_ids_sha256": digest(("\n".join(sorted(have)) + "\n").encode()),
        "categories": parts,
        "scope": "Internal source qualification only; no additional focused/isolated reruns or pytest subtests counted as distinct primary tests.",
        "external_release_acceptance": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("commit")
    p.add_argument("tree")
    for x in ("core", "pg", "temporal"):
        p.add_argument(x, type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            combine(
                {k: getattr(a, k) for k in ("core", "pg", "temporal")}, a.commit, a.tree
            ),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    )
