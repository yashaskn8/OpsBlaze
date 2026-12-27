"""Secondary metric-only DEV transfer. Never score partial multimodal data as full."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.shortlist_policy import guarded_shortlist
from scripts.official_omega_xiii_baro import official, rank
from scripts.replay_observed_trace_rca import DATES, MANIFEST, verified
from scripts.replay_omega_xiii_causal import read_metrics


def predict_metrics(root: Path, catalogue: Path, source_dir: Path) -> dict:
    plan = json.loads(MANIFEST.read_text())
    raw = catalogue.read_bytes()
    if hashlib.sha256(raw).hexdigest() != plan["catalogue_sha256"]:
        raise ValueError("outcome-free incident catalogue changed")
    population = json.loads(raw)
    if any(row.keys() != {"case_id", "system", "inject_time"} for row in population):
        raise ValueError("unexpected catalogue fields")
    method = official(source_dir)
    results, receipts = [], {}
    for system, day in DATES.items():
        paths = []
        for name, item in sorted(plan["files"].items()):
            if not name.startswith(f"{system}/telemetry/{day}/metric/"):
                continue
            path = root / (system + "_" + day) / Path(name).name
            receipts[name] = verified(path, item)
            paths.append(path)
        cases = [r for r in population if r["system"] == system.lower()]
        for case in read_metrics(system, cases, paths):
            cfg = {"v4": CausalEngineConfig.omega_xi_v4(), "v5": CausalEngineConfig.omega_xii_v5()}
            candidates, series = case["candidates"], case["series"]
            rows = {}
            for name, config in cfg.items():
                out = rank_causal_case(candidates=candidates, series_by_column=series, config=config)
                rows[name] = {k: out[k] for k in ("ranking", "abstain", "confidence")}
            order, abstain, covered = rank(candidates, series, method)
            orig = rows["v4"]["ranking"]
            guard = [*guarded_shortlist(orig[:3], order[0] if order else None, proposer_abstains=abstain), *orig[3:]]
            rows["published_baro"] = {"ranking": order, "abstain": abstain, "scored_entities": covered}
            rows["guarded_baro_v4"] = {"ranking": guard, "abstain": rows["v4"]["abstain"]}
            results.append({"case_id": case["case_id"], "inject_time": case["inject_time"],
                            "system": system, "candidates": candidates, "methods": rows})
    if len(results) != len(population) or len({r["case_id"] for r in results}) != len(population):
        raise ValueError("incomplete metric-only population")
    return {"scope": "secondary metric-only exploratory DEV; not full multimodal or externally protected",
            "dataset_revision": plan["revision"], "catalogue_sha256": plan["catalogue_sha256"],
            "files_sha256": receipts, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = predict_metrics(args.root, args.catalogue, args.source_dir)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
