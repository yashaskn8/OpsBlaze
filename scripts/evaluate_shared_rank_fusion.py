"""Reproduce mixed or negative rank-fusion results without treating models as sensors.

Two phase CLI: export derived predictions first; score only after both files are pinned.
Uses only the preregistered public DEV roster and its fixed metric-only outputs.
"""

import argparse
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

from scripts.score_openrca_dev_predictions import CATALOG, DATES, adjudicate, pinned

PIN = "3e10608f092e4460c06c61955c07eaa2e3049abaf7cb13dec34c3af4e3e2d9a4"
ARMS = ("v4", "v5", "published_baro", "guarded_baro_v4")


def weighted(groups, roster, *, unique):
    """Equal weight per family. Counts are rankings, not probabilities."""
    totals = defaultdict(float)
    for group in groups:
        if unique:
            group = list(dict.fromkeys((tuple(r), a) for r, a in group))
        if not group:
            continue
        for rank, _ in group:
            if len(set(rank)) != len(rank) or not set(rank) <= roster:
                raise ValueError("invalid ranked roster")
            for i, entity in enumerate(rank, 1):
                totals[entity] += 1 / ((60 + i) * len(group))
    return sorted(totals, key=lambda e: (-totals[e], e))


def pairwise(x, y):
    pairs = [(a == 1, b == 1) for a, b in zip(x, y, strict=True)]
    wins = sum((not a) and b for a, b in pairs)
    losses = sum(a and not b for a, b in pairs)
    n = wins + losses
    k = min(wins, losses)
    return {
        "wins": wins,
        "reversals": losses,
        "ties": len(pairs) - n,
        "exact_two_sided_p": min(
            1, 2 * sum(math.comb(n, j) for j in range(k + 1)) / 2**n
        )
        if n
        else 1,
        "inference_limit": "Within-incident paired descriptive sign test. Only two system-days; shared incidents and observability preclude an independent site generalization.",
    }


def enrich(case):
    methods = case["methods"]
    if set(methods) != set(ARMS):
        raise ValueError("unexpected method set")
    roster = set(case["candidates"])
    if len(roster) != len(case["candidates"]):
        raise ValueError("duplicate entity")
    d = {k: (tuple(v["ranking"]), v["abstain"]) for k, v in methods.items()}
    if any(
        type(a) is not bool or len(set(r)) != len(r) or not set(r) <= roster
        for r, a in d.values()
    ):
        raise ValueError("inconsistent decision or cohort")
    core = [d["v4"], d["v5"]]
    baro = [d["published_baro"]]
    families = [core, baro]
    result = {k: {"ranking": list(r), "abstain": a} for k, (r, a) in d.items()}
    f = [weighted([g], roster, unique=True) for g in families]

    def add(name, groups, unique):
        rank = weighted(groups, roster, unique=unique)
        support = all(any(r and not a for r, a in g) for g in families)
        quorum = bool(rank and support and all(r and r[0] == rank[0] for r in f))
        result[name] = {"ranking": rank, "abstain": not quorum}

    add("rrf_plain", [[z] for z in core + baro], False)
    add("rrf_balanced", families, True)
    add("rrf_plain_clone_v4", [[z] for z in core + baro + [d["v4"]]], False)
    add("rrf_balanced_clone_v4", [core + [d["v4"]], baro], True)
    for name, group, ranking in zip(
        ("without_baro", "without_v4_v5"), families, f, strict=True
    ):
        result[name] = {
            "ranking": ranking,
            "abstain": not any(r and not a for r, a in group),
        }
    if result["rrf_balanced"] != result["rrf_balanced_clone_v4"]:
        raise ValueError("clone invariance violated")
    return {
        **{k: case[k] for k in ("case_id", "inject_time", "candidates")},
        "methods": result,
    }


def export(src, catalog, out):
    inp = json.loads(pinned(src, PIN))
    roster = json.loads(pinned(catalog, CATALOG))
    rows = inp["cases"]
    ids = [r["case_id"] for r in rows]
    if (
        inp["catalogue_sha256"] != CATALOG
        or len(ids) != 28
        or len(set(ids)) != 28
        or set(ids) != {r["case_id"] for r in roster}
    ):
        raise ValueError("public DEV cohort mismatch")
    out.mkdir(parents=True, exist_ok=True)
    ans = {}
    for sys in DATES:
        cat = {r["case_id"]: r["inject_time"] for r in roster if r["system"] == sys}
        cases = [enrich(row) for row in rows if row["case_id"] in cat]
        if len(cases) != len(cat) or any(
            r["inject_time"] != cat[r["case_id"]] for r in cases
        ):
            raise ValueError("source clock drift")
        blob = json.dumps(
            {"catalogue_sha256": CATALOG, "system": sys, "cases": cases},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        with (out / (sys + ".json")).open("xb") as f:
            f.write(blob)
        ans[sys] = hashlib.sha256(blob).hexdigest()
    return ans


def score(catalog, folder, truth, pins):
    files = {s: folder / (s + ".json") for s in DATES}
    receipt = adjudicate(catalog, files, pins, truth)
    by = {s: [] for s in ("all", *DATES)}
    for r in receipt["cases"]:
        by["all"].append(r)
        by[r["system"]].append(r)
    receipt["prespecified_paired_top1"] = {
        scope: {
            name: pairwise(
                [x["rrf_balanced"]["rank"] for x in rows],
                [x[name]["rank"] for x in rows],
            )
            for name in (
                "rrf_plain",
                "rrf_plain_clone_v4",
                "rrf_balanced_clone_v4",
                "v4",
                "v5",
                "published_baro",
                "guarded_baro_v4",
                "without_baro",
                "without_v4_v5",
            )
        }
        for scope, rows in by.items()
    }
    extra = {}
    for sys in DATES:
        data = json.loads(pinned(files[sys], pins[sys]))["cases"]
        extra[sys] = {}
        for m in ("rrf_plain", "rrf_balanced"):
            clone = m + "_clone_v4"
            extra[sys][m] = {
                "rankings_changed_on_extra_v4_vote": sum(
                    x["methods"][m]["ranking"] != x["methods"][clone]["ranking"]
                    for x in data
                ),
                "winners_changed_on_extra_v4_vote": sum(
                    x["methods"][m]["ranking"][:1] != x["methods"][clone]["ranking"][:1]
                    for x in data
                ),
            }
        extra[sys]["families_top1_disagree"] = sum(
            x["methods"]["without_baro"]["ranking"][:1]
            != x["methods"]["without_v4_v5"]["ranking"][:1]
            for x in data
        )
    receipt.update(
        {
            "offline_arm": "Exploratory readout, not a runtime Core12 or extended19 integration or independent signals.",
            "input_sha256": PIN,
            "clone_and_disagreement": extra,
            "preregistration": "cf93c56f004bc194fbecb4560135af64fa89201d",
            "real_world_effect_authorized": False,
        }
    )
    return receipt


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("export")
    for k in ("input", "catalog", "output"):
        a.add_argument(k, type=Path)
    a = sub.add_parser("score")
    for k in ("catalog", "folder", "truth"):
        a.add_argument(k, type=Path)
    for k in DATES:
        a.add_argument(k + "_sha")
    v = p.parse_args()
    out = (
        export(v.input, v.catalog, v.output)
        if v.command == "export"
        else score(
            v.catalog, v.folder, v.truth, {s: getattr(v, s + "_sha") for s in DATES}
        )
    )
    print(json.dumps(out, sort_keys=True, indent=2, allow_nan=False))
