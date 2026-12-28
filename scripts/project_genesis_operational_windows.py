"""Build label-free summaries and bounded native records for a steward's one-minute windows."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

import numpy as np
import pyarrow.parquet as pq

FAMILIES = ("logs", "metrics", "traces")
CAP = 128  # Event budget per original modality, identical for each configuration.


def _fingerprint(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


def _read(directory, name):
    path = directory / f"{name}.parquet"
    return pq.read_table(path, use_threads=False).to_pylist() if path.is_file() else []


def _summarize(groups):
    result = {}
    for key, values in groups.items():
        vals = np.asarray(values)
        if vals.size:
            result[f"{key}:q50"] = float(np.median(vals))
            result[f"{key}:q95"] = float(np.quantile(vals, 0.95))
    return result


def project(directory):
    families, records, tally = {}, {}, {}
    for family in FAMILIES:
        rows = _read(directory, family)
        groups, by_service, events = defaultdict(list), defaultdict(list), {}
        for row in rows:
            svc = row.get("service_name")
            if svc:
                by_service[svc].append(row)
        def add(source_row, *, producer=family, sink=events, **value):
            eid = _fingerprint([producer, source_row])
            sink[eid] = {"source": producer, "event_id": eid, **value}
        if family == "logs":
            for svc, items in by_service.items():
                levels = Counter(str(r.get("level") or "").upper() for r in items)
                groups["logs/service_count"].append(len(items))
                reported = len(items) - levels[""]
                if reported:
                    groups["logs/error_share"].append(sum(levels[k] for k in ("ERROR", "FATAL", "CRITICAL")) / reported)
                    groups["logs/warn_share"].append(sum(levels[k] for k in ("WARN", "WARNING")) / reported)
                for r in items:
                    error = str(r.get("level") or "").upper() in ("ERROR", "FATAL", "CRITICAL")
                    add(r, asset=svc, time_ns=r["time_ns"], kind="log", action="error" if error else "audit",
                        outcome="failure" if error else "unknown")
        if family == "metrics":
            # Use native gauges only. Do not compare physical units across KPI keys,
            # or turn service counters / trace-derived histograms into new modalities.
            for svc, items in by_service.items():
                per_kpi = defaultdict(list)
                for r in items:
                    v, k = r["value"], r["metric"]
                    if v is None or not math.isfinite(v) or not isinstance(k, str):
                        continue
                    per_kpi[k].append(v)
                    if k == "jvm.cpu.recent_utilization" and 0.85 <= v <= 1.0:
                        add(r, asset=svc, time_ns=r["time_ns"], kind="metric", action="saturation",
                            outcome="unknown", cpu_ratio=v)
                for k, vs in per_kpi.items():
                    groups[f"metrics/{k}"].append(median(vs))
        if family == "traces":
            parents = defaultdict(set)
            for r in rows:
                if r["trace_id"] and r["span_id"] and r["service_name"]:
                    parents[(r["trace_id"], r["span_id"])].add(r["service_name"])
            for svc, items in by_service.items():
                # Preserve native duration units; no unsupported ms conversion.
                ds = [r["duration"] for r in items if r["duration"] is not None]
                if ds:
                    groups["traces/duration50"].append(float(np.median(ds)))
                    groups["traces/duration95"].append(float(np.quantile(ds, .95)))
                n_status = n_error = 0
                for r in items:
                    code, status = r.get("attr.http.response.status_code"), str(r.get("attr.status_code") or "").upper()
                    if status in ("ERROR", "STATUS_CODE_ERROR") or (code is not None and 500 <= code <= 599):
                        outcome = "failure"
                    elif status in ("OK", "STATUS_CODE_OK") or (code is not None and 200 <= code < 400):
                        outcome = "success"
                    else:
                        outcome = "unknown"
                    n_status += outcome != "unknown"
                    n_error += outcome == "failure"
                    real_peers = parents[(r["trace_id"], r["parent_span_id"])]
                    if len(real_peers) == 1 and svc not in real_peers:
                        add([r["trace_id"], r["span_id"]], asset=next(iter(real_peers)), peer=svc,
                            time_ns=r["time_ns"], kind="trace", action="request", outcome=outcome)
                if n_status:
                    groups["traces/error_share"].append(n_error / n_status)
                groups["traces/service_count"].append(len(items))
        families[family] = _summarize(groups)
        # Fixed hash sampling, not a label-, failure- or file-order-dependent cap.
        keys = sorted(events)[:CAP]
        records[family] = [events[k] for k in keys]
        tally[family] = {"raw": len(rows), "projectable": len(events), "used": len(keys)}
    return {"families": families, "records": records, "tally": tally}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for w in json.loads((args.input / "manifest.json").read_text()):
        key = w["window_id"]
        directory = args.input / w["split"] / key
        out = args.output / (key + ".json")
        if (directory / "READY").is_file() and not out.exists():
            result = project(directory)
            out.write_text(json.dumps({**w, **result}, sort_keys=True, allow_nan=False))
            print(key, w["split"], flush=True)


if __name__ == "__main__":
    main()
