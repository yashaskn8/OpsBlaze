"""Paired, previously exposed DEV-only strict observed fanout diagnostic.

Both arms use exactly the same as-admitted gauge and observed-span inputs.
The only configuration difference is require_observed_fanout_evidence.
No labels, held inputs, new population or action authority are used here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import replace
from pathlib import Path

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.enriched_rca_features import extract_observed_trace_features
from scripts.genesis2_trace_run import read_phase_traces
from scripts.genesis_causal_prepare import PHASES, phase_gauges, row_names


def run_case(folder: Path) -> dict:
    tick = time.process_time()
    roster = set()
    phase_values = []
    phase_rows = []
    receipts = {}
    for phase in PHASES:
        values, _ = phase_gauges(folder / f"{phase}_metrics.parquet")
        phase_values.append(values)
        for kind in ("metrics", "metrics_sum", "metrics_histogram", "logs", "traces"):
            roster |= row_names(folder / f"{phase}_{kind}.parquet")
        rows, receipts[phase] = read_phase_traces(folder / f"{phase}_traces.parquet", phase)
        phase_rows.append(rows)
    candidates = sorted(roster)
    dense = {key: tuple([v for v in phase.get(key, []) if v is not None] for phase in phase_values)
             for key in sorted(phase_values[0].keys() | phase_values[1].keys())}
    normal, incident = phase_rows
    offset = 1 + max((r[5] for r in normal), default=0.0)
    shifted = [(*r[:5], r[5] + offset, *r[6:]) for r in incident]
    trace = extract_observed_trace_features(normal + shifted, inject_time=offset, candidate_services=roster)
    ingest_cpu = time.process_time() - tick
    baseline = CausalEngineConfig.omega_xi_v4()
    methods = {}
    for name, cfg in (("v4_multimodal_legacy_fanout", baseline),
                      ("v4_multimodal_observed_fanout", replace(baseline, require_observed_fanout_evidence=True))):
        tick = time.process_time()
        r = rank_causal_case(candidates=candidates, series_by_column=dense, trace_v2=trace, config=cfg)
        methods[name] = {"ranking": r["ranking"], "abstain": r["abstain"], "confidence": r["confidence"],
                         "roots": [] if r["abstain"] else r["ranking"][:1], "cpu_s": time.process_time() - tick,
                         "fusion_mode": r["fusion_mode"], "hypothesis_scores": {h["service"]: h["score"] for h in r["hypotheses"]}}
    return {"case_id": folder.name, "candidate_roster": candidates, "methods": methods,
            "receipts": receipts, "ingest_cpu_s": ingest_cpu, "effect_authorized": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    expected = {"dev": 12, "exposed_dev": 4}.get(args.split.name)
    if expected is None:
        raise ValueError("This runner admits only existing exposed development splits")
    folders = [f for f in sorted(args.split.iterdir()) if f.is_dir() and (f / "READY").is_file()]
    if len(folders) != expected:
        raise ValueError("incomplete locked development population")
    with args.output.open("x", encoding="utf-8") as out:
        for folder in folders:
            r = run_case(folder)
            out.write(json.dumps(r, allow_nan=False, sort_keys=True) + "\n")
            out.flush()
            a, b = r["methods"].values()
            print(json.dumps({"case_id": folder.name, "same_rank": a["ranking"] == b["ranking"],
                              "score_changes": a["hypothesis_scores"] != b["hypothesis_scores"],
                              "cpu_s": r["ingest_cpu_s"] + a["cpu_s"] + b["cpu_s"]}), flush=True)
    print(json.dumps({"cases": expected, "prediction_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__ == "__main__":
    main()
