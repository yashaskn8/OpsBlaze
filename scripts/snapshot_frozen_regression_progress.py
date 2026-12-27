"""Preserve genuine completed pytest nodes during long qualification without implying completion."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path


def digest(b):
    return hashlib.sha256(b).hexdigest()


def part(directory):
    names = (directory / "collected.txt").read_bytes()
    collection = json.loads((directory / "collection.json").read_bytes())
    ids = names.decode().splitlines()
    if len(set(ids)) != len(ids) or collection != {
        "sha256": digest(names),
        "nodes": len(ids),
    }:
        raise ValueError("invalid frozen collection")
    raw = (directory / "phases.jsonl").read_bytes()
    # A concurrently appended final fragment has not been committed by the producer.
    prefix = raw[: raw.rfind(b"\n") + 1]
    events = defaultdict(list)
    for line in prefix.splitlines():
        v = json.loads(line)
        if v["when"] not in {"setup", "call", "teardown"} or v["outcome"] not in {
            "passed",
            "failed",
            "skipped",
        }:
            raise ValueError("unknown phase or outcome")
        events[v["node"]].append(v)
    if set(events) - set(ids):
        raise ValueError("unregistered node")
    settled = {}
    started = []
    for node, rows in events.items():
        primary = [r for r in rows if not r["subtest"]]
        phases = [r["when"] for r in primary]
        if len(phases) != len(set(phases)):
            raise ValueError("duplicate primary phase")
        if "teardown" not in phases:
            started.append(node)
            continue
        if any(
            r["outcome"] == "failed" and r["when"] in {"setup", "teardown"}
            for r in rows
        ):
            state = "error"
        elif any(r["outcome"] == "failed" for r in rows):
            state = "failed"
        elif any(r["outcome"] == "skipped" for r in rows):
            state = "skipped"
        elif set(phases) == {"setup", "call", "teardown"} and all(
            r["outcome"] == "passed" for r in rows
        ):
            state = "passed"
        else:
            raise ValueError("settled node without a complete known outcome")
        settled[node] = state
    return set(ids), {
        "population": collection,
        "settled": settled,
        "settled_counts": dict(Counter(settled.values())),
        "in_progress": started,
        "not_started": len(ids) - len(events),
        "complete_phase_log_prefix_sha256": digest(prefix),
        "complete_phase_log_prefix_bytes": len(prefix),
        "last_phase_utc": max(
            (r["utc"] for rows in events.values() for r in rows), default=None
        ),
        "final_pytest_session_reported": (directory / "session.json").exists(),
    }


def snapshot(directories, source, tree):
    seen = set()
    categories = {}
    overall = Counter()
    for name, p in directories.items():
        ids, rows = part(p)
        if seen & ids:
            raise ValueError("overlap between primary populations")
        seen |= ids
        categories[name] = rows
        overall.update(rows["settled_counts"])
    return {
        "as_of_utc": datetime.now(UTC).isoformat(),
        "git_source": source,
        "git_tree": tree,
        "primary_population": len(seen),
        "primary_sorted_node_ids_sha256": digest(
            ("\n".join(sorted(seen)) + "\n").encode()
        ),
        "settled_unique_counts": dict(overall),
        "not_yet_settled": len(seen) - sum(overall.values()),
        "categories": categories,
        "final_qualification": False,
        "scope": "Time-stamped partial primary ledger. Reruns, focused checks and subtests aren't new primary tests. No provisional pass or coverage is assigned to uncompleted nodes; use final cumulative receipt for closure.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source")
    p.add_argument("tree")
    for name in ("core", "pg", "temporal"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    print(
        json.dumps(
            snapshot(
                {k: getattr(args, k) for k in ("core", "pg", "temporal")},
                args.source,
                args.tree,
            ),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
