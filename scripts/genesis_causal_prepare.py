"""Prepare admitted, opaque W2 observation folders; never reads truth or labels.

Requires optional PyArrow for the archival research pipeline, not runtime.
Source schemas as projected by W2. Metric timestamps are relative ns; trace duration
is ns. Both windows have independent phase origins. Five-second gauge bins retain
missingness. Logs/sums/histograms contribute service roster only, not invented rates.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from pathlib import Path
from statistics import median

import pyarrow.compute as pc
import pyarrow.parquet as pq

from backend.evaluation.enriched_rca_features import extract_observed_trace_features

BIN_NS = 5_000_000_000
MAX_PHASE_SPANS = 250_000
PHASES = ("normal", "abnormal")


def row_names(path):
    arr = pq.read_table(path, columns=["service_name"], use_threads=False)["service_name"]
    return {v for v in pc.unique(arr).to_pylist() if v}


def phase_gauges(path):
    data = pq.read_table(path, columns=["time_ns", "service_name", "metric", "value"],
                         use_threads=False).to_pydict()
    groups = defaultdict(lambda: defaultdict(list))
    max_bin = 0
    for ts, svc, metric, val in zip(data["time_ns"], data["service_name"], data["metric"], data["value"]):
        if ts is None or ts < 0:
            continue
        slot = ts // BIN_NS
        if slot >= 4096:
            raise ValueError("gauge window exceeds research budget")
        max_bin = max(max_bin, slot)
        if (not svc or not metric or not isinstance(val, (float, int))
                or not -1e100 <= val <= 1e100 or not math.isfinite(val)):
            continue
        groups[f"{svc}_{metric}"][slot].append(float(val))
    n = max_bin + 1
    return {k: [median(v[i]) if i in v else None for i in range(n)] for k, v in groups.items()}, n


def trace_rows(path, phase, origin):
    columns = ["service_name", "trace_id", "span_id", "parent_span_id", "operation_id",
               "duration", "time_ns", "attr.status_code"]
    table = pq.read_table(path, columns=columns, use_threads=False).to_pydict()
    nrows = len(table["trace_id"])
    # Whole-trace deterministic admission preserving parent links; if cap reached,
    # omit complete later trace groups rather than cut them into partial chains.
    counts = defaultdict(int)
    for tid in table["trace_id"]:
        if tid:
            counts[tid] += 1
    allowed = set()
    remaining = MAX_PHASE_SPANS
    for tid, count in sorted(counts.items()):
        if count <= remaining:
            allowed.add(tid)
            remaining -= count
    produced = []
    for svc, tid, sid, pid, op, duration, ts, status in zip(*(table[k] for k in columns)):
        if not svc or tid not in allowed or not sid or duration is None or ts is None:
            continue
        # OTel Unset is not equivalent to success. Only explicit recognized status.
        status = {"Ok": "OK", "Error": "ERROR"}.get(status)
        produced.append((phase + ":" + tid, sid, pid or None, svc, op or "",
                         origin + ts / 1e9, duration / 1e3, status))
    return produced, nrows


def prepare_case(directory):
    if not (directory / "READY").is_file():
        raise ValueError("incomplete projected case")
    start = time.process_time()
    candidates = set()
    series = []
    n_bins = []
    for phase in PHASES:
        values, n = phase_gauges(directory / f"{phase}_metrics.parquet")
        series.append(values)
        n_bins.append(n)
        for kind in ("metrics", "metrics_sum", "metrics_histogram", "logs", "traces"):
            candidates |= row_names(directory / f"{phase}_{kind}.parquet")
    combined = {}
    for col in sorted(series[0].keys() | series[1].keys()):
        # Keep complete vector lengths but do not fabricate absent sensors.
        combined[col] = [values.get(col, [None] * n) for values, n in zip(series, n_bins)]
    # Independent archive phases are offset on an invented plotting axis solely to
    # distinguish their boundaries; no real incident timestamp or injected truth.
    normal, n_normal = trace_rows(directory / "normal_traces.parquet", "pre", 0.0)
    offset = 1 + max((r[5] for r in normal), default=0.0)
    incident, n_incident = trace_rows(directory / "abnormal_traces.parquet", "post", offset)
    trace = extract_observed_trace_features(normal + incident, inject_time=offset,
                                           candidate_services=candidates)
    # Use only temporally overlapping pre-phase parent-child receipts in new graph.
    edges = [[e["caller"], e["callee"]] for e in trace["edges_v2"] if e["pre_calls"] > 0]
    case = {"case_id": directory.name, "candidates": sorted(candidates), "series": combined,
            "edges": edges, "aligned": True, "trace_v2": trace}
    receipt = {"case_id": directory.name, "candidates": len(candidates),
               "gauge_columns": len(combined), "normal_bins": n_bins[0], "incident_bins": n_bins[1],
               "normal_trace_rows": n_normal, "incident_trace_rows": n_incident,
               "normal_trace_rows_submitted": len(normal), "incident_trace_rows_submitted": len(incident),
               "edge_count": len(edges), "prepare_cpu_s": time.process_time() - start}
    return case, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as out, args.receipts.open("x", encoding="utf-8") as receipt:
        for folder in sorted(args.split.iterdir()):
            if not folder.is_dir() or not (folder / "READY").is_file():
                continue
            c, r = prepare_case(folder)
            out.write(json.dumps(c, allow_nan=False, sort_keys=True) + "\n")
            out.flush()
            receipt.write(json.dumps(r, allow_nan=False, sort_keys=True) + "\n")
            receipt.flush()
            print(json.dumps(r, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
