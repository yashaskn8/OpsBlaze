"""Negative control using archival row counts / presence only (not measured values)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.evaluation.operational_fusion import Window, family_distances

FAMILIES = ("logs", "metrics", "traces")


def controls(projections, dev):
    truth = {r["window_id"]: r for r in dev}
    if truth.keys() != {k for k,r in projections.items() if r["split"] == "dev"}:
        raise ValueError("only exact development truth may enter")
    rows = {i:Window(r["system_group"], {f:{"rows":float(r["tally"][f]["raw"])} for f in FAMILIES})
            for i,r in projections.items()}
    normals = {i:rows[i] for i,r in truth.items() if r["incident"] is False}
    records = []
    for i, window in sorted(rows.items()):
        refs = [n for k,n in normals.items() if i not in truth or truth[k]["dev_case_id"] != truth[i]["dev_case_id"]]
        dist = family_distances(window,refs)
        n_missing = sum(f["rows"] == 0 for f in window.families.values())
        records.append({"window_id":i, "split":projections[i]["split"], "scores":{
            "control:row_counts_only":sum(dist.values())/len(dist) if dist else None,
            "control:missing_fraction":n_missing/len(FAMILIES)
        }})
    return records


def main():
    ap = argparse.ArgumentParser()
    for arg in ("projections","dev_truth","split","output"):
        ap.add_argument(arg)
    args = ap.parse_args()
    rows = {p.stem:json.loads(p.read_bytes()) for p in Path(args.projections).glob("*.json")}
    records = [r for r in controls(rows,json.loads(Path(args.dev_truth).read_bytes())) if r["split"] == args.split]
    Path(args.output).write_text(json.dumps({"predictions":records},sort_keys=True,allow_nan=False))


if __name__ == "__main__":
    main()
