"""Score frozen public development rankings; deny incomplete, different or duplicate populations."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean

from scripts.score_archived_sso_queue import wilson

DATES = {"bank": "2021_03_09", "telecom": "2020_05_26"}
SOURCES = {
    "bank": "eea788a8c6d07d5d9567067d1e740fe71f3221d8357f0e12e1c643c42cbd15f7",
    "telecom": "a98aa504db6604d6008dc815d3a30babb96caedc199bffcaf70b6677da2f65e2",
}
CATALOG = "b54a2a67a08c820e48f19f8a5179c2aaaa161f78d0cf1a557ffe04b385625edb"


def pinned(path, expected):
    b = path.read_bytes()
    if hashlib.sha256(b).hexdigest() != expected:
        raise ValueError("frozen identity mismatch: " + path.name)
    return b


def operating_metrics(rows, method):
    n = len(rows)
    if not n:
        raise ValueError("empty subgroup")
    answered = [r for r in rows if not r[method]["abstain"]]

    def hits(group, k):
        return sum(bool(x[method]["rank"] and x[method]["rank"] <= k) for x in group)

    raw1 = hits(rows, 1)
    return {
        "cases": n,
        "candidate_recall_count": sum(r["in_candidate_set"] for r in rows),
        **{"forced_top" + str(k): hits(rows, k) for k in (1, 3, 5)},
        "mrr": mean(1 / r[method]["rank"] if r[method]["rank"] else 0.0 for r in rows),
        "answered": len(answered),
        "coverage": len(answered) / n,
        "actionable_top1": hits(answered, 1),
        "actionable_top3": hits(answered, 3),
        "correct_among_answered": hits(answered, 1) / len(answered)
        if answered
        else None,
        "descriptive_top1_wilson_95": wilson(raw1, n),
    }


def adjudicate(catalog_file, evidence_files, pins, truth_dir):
    catalog = json.loads(pinned(catalog_file, CATALOG))
    populations = {}
    for s in DATES:
        input_file = json.loads(pinned(evidence_files[s], pins[s]))
        cat = [r for r in catalog if r["system"] == s]
        if (
            input_file["catalogue_sha256"] != CATALOG
            or input_file["system"].lower() != s
        ):
            raise ValueError("unfrozen catalogue or source system")
        rows = input_file["cases"]
        if len(rows) != len(cat) or {r["case_id"] for r in rows} != {
            r["case_id"] for r in cat
        }:
            raise ValueError("incomplete or duplicate development IDs")
        populations[s] = rows
    # Both prediction files and case rosters must pass before opening either truth file.
    actual = {}
    for s, d in DATES.items():
        p = truth_dir / (s + "-record.csv")
        raw = pinned(p, SOURCES[s]).decode("utf-8-sig")
        for idx, r in enumerate(csv.DictReader(raw.splitlines())):
            if r["datetime"].startswith(d.replace("_", "-")):
                t = float(r["timestamp"])
                t = t / 1000 if t > 1e12 else t
                actual[f"openrca_{s}_{d}_{idx:03d}"] = (r["component"].strip(), t)
    cases = []
    common_methods = None
    for s, rows in populations.items():
        for r in rows:
            root, t = actual[r["case_id"]]
            roster = r["candidates"]
            if (
                r["inject_time"] != t
                or not isinstance(roster, list)
                or len(set(roster)) != len(roster)
            ):
                raise ValueError("metadata or candidate roster drift")
            methods = r["methods"]
            if common_methods is None:
                common_methods = set(methods)
            if set(methods) != common_methods:
                raise ValueError("varying method set")
            out = {
                "case_id": r["case_id"],
                "system": s,
                "in_candidate_set": root in roster,
                "roster_sha256": hashlib.sha256(
                    json.dumps(sorted(roster), separators=(",", ":")).encode()
                ).hexdigest(),
            }
            for m, decision in methods.items():
                ranking = decision["ranking"]
                abstain = decision["abstain"]
                if (
                    type(abstain) is not bool
                    or not isinstance(ranking, list)
                    or len(ranking) != len(set(ranking))
                    or not set(ranking) <= set(roster)
                ):
                    raise ValueError("invalid ranking or abstention")
                out[m] = {
                    "rank": ranking.index(root) + 1 if root in ranking else None,
                    "abstain": abstain,
                    "ranked_count": len(ranking),
                }
            cases.append(out)
    if len(cases) != 28 or len(actual) != 28:
        raise ValueError("unexpected denominator")
    mlist = sorted(common_methods)
    groups = {
        k: [r for r in cases if k == "all" or r["system"] == k]
        for k in ("all", "bank", "telecom")
    }
    result = {
        k: {m: operating_metrics(rows, m) for m in mlist} for k, rows in groups.items()
    }
    pairs = {}
    for a in mlist:
        for b in mlist:
            if a >= b:
                continue
            win = sum(r[a]["rank"] != 1 and r[b]["rank"] == 1 for r in cases)
            loss = sum(r[a]["rank"] == 1 and r[b]["rank"] != 1 for r in cases)
            pairs[a + "->" + b] = {
                "forced_top1_wins": win,
                "forced_top1_reversals": loss,
            }
    return {
        "metrics": result,
        "paired": pairs,
        "cases": cases,
        "source_record_sha256": SOURCES,
        "predictions_sha256": pins,
        "scope": "Previously designated public DEV dates. Injection-time informed. Methods share case-level candidate inputs. No held-population or production claim.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("truth_dir", type=Path)
    for s in DATES:
        p.add_argument(s, type=Path)
        p.add_argument(s + "_sha")
    a = p.parse_args()
    print(
        json.dumps(
            adjudicate(
                a.catalog,
                {s: getattr(a, s) for s in DATES},
                {s: getattr(a, s + "_sha") for s in DATES},
                a.truth_dir,
            ),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
