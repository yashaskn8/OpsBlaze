"""Freeze blinded native and producer-level scores; label file is restricted to DEV."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from backend.evaluation.operational_fusion import (
    Window,
    family_distances,
    fit_reliability,
    fuse,
)

FAMILIES = ("logs", "metrics", "traces")


def predict(projections, native, dev_labels):
    ids = set(projections)
    dev_only = {i for i in ids if projections[i]["split"] == "dev"}
    labels = {r["window_id"]: r for r in dev_labels}
    if set(labels) != dev_only or len(labels) != len(dev_labels):
        raise ValueError("requires exact DEV outcome roster only")
    raw = {i: Window(r["system_group"], r["families"]) for i, r in projections.items()}
    pairs = defaultdict(dict)
    for i, row in labels.items():
        if type(row["incident"]) is not bool or row["incident"] in pairs[row["dev_case_id"]]:
            raise ValueError("invalid DEV pairing")
        pairs[row["dev_case_id"]][row["incident"]] = i
    if len(pairs) != 6 or any(set(pair) != {False, True} for pair in pairs.values()):
        raise ValueError("expected six complete, distinct DEV pairs")
    normals = {c: raw[p[False]] for c, p in pairs.items()}
    dev_paired = []
    family = {}
    for case, pair in pairs.items():
        ref = [n for c, n in normals.items() if c != case]
        for i in pair.values():
            family[i] = family_distances(raw[i], ref)
        dev_paired.append((family[pair[False]], family[pair[True]]))
    weights = fit_reliability(dev_paired)
    for i in ids - labels.keys():
        family[i] = family_distances(raw[i], list(normals.values()))
    strongest = min(weights, key=lambda f: (-weights[f], f)) if weights else None
    # Role chosen only on DEV (separate from strongest single raw primitive).
    all_roles = sorted({r for i in labels for r in native[i]["results"]["extended"]["votes"]})
    def role_hits(r):
        return sum(bool(native[i]["results"]["extended"]["votes"].get(r)) == row["incident"] for i,row in labels.items())
    best_role = min(all_roles, key=lambda r:(-role_hits(r),r)) if all_roles else None
    result = []
    for i in sorted(ids):
        n = native[i]["results"]
        e = n["extended"]
        votes = e["votes"]
        f = family[i]
        fs = fuse(f, weights)
        scores = {**{f"raw:{k}":f.get(k) for k in FAMILIES},
                  "raw:strongest_dev": f.get(strongest), **{f"fusion:{k}":v for k,v in fs.items()},
                  "native:core12":n["core"], "native:extended19":e["triage"], "native:graph":e["graph"],
                  "native:strongest_dev":int(votes.get(best_role, False)), "native:simple_role_sum": sum(votes.values()),
                  "native:roles_majority":int(2*sum(votes.values())>len(votes)),
                  "native:producer_majority":int(2*len(set(e["source_families"]))>sum(bool(projections[i]["tally"][k]["used"]) for k in FAMILIES)),
                  **{f"native_role:{k}": int(v) for k,v in votes.items()}}
        for k in FAMILIES:
            scores[f"fusion:without_{k}"] = fuse({s:v for s,v in f.items() if s!=k}, weights)["reliable"]
        result.append({"window_id":i, "split":projections[i]["split"], "scores":scores})
    return {"dev_pairs":len(pairs), "dev_reliability":weights,"best_family_dev":strongest,"best_native_role_dev":best_role,
            "specification":"binary fault-window presence, blind scores not compromise; unsupported raw modality is null, not zero",
            "predictions":result}


def main():
    ap = argparse.ArgumentParser()
    for arg in ("projections","native","dev_truth","output"):
        ap.add_argument(arg,type=Path)
    args = ap.parse_args()
    ps = {p.stem:json.loads(p.read_text()) for p in args.projections.glob("*.json")}
    ns = {p.stem:json.loads(p.read_text()) for p in args.native.glob("*.json") if not p.stem.endswith("-ablate")}
    if set(ps) != set(ns):
        raise ValueError(f"unmatched population: {len(ps)} projected, {len(ns)} native")
    output = predict(ps, ns, json.loads(args.dev_truth.read_text()))
    args.output.write_text(json.dumps(output,sort_keys=True,allow_nan=False))
    print(len(ps), hashlib.sha256(args.output.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
