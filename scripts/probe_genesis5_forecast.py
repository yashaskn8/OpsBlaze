"""Reproduce the synthetic cost/equivalence probe (not a field accuracy grade).

Pin to one CPU with OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1. Run this module
with a new output JSON path. No data downloads, writes to the API or training.
"""

import argparse
import gc
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

import numpy as np

from backend.security_forecasting import forecast_series
from scripts import genesis4_forecast as dense
from scripts import genesis5_forecast as compact


def windows():
    rng = np.random.default_rng(852151)
    t = np.arange(500)
    for i in range(36):
        offset = 11 * i
        y = (120 + 35 * np.sin((t + offset) * 2 * np.pi / 24)
             + 12 * np.cos((t + offset) * 2 * np.pi / 168))
        y += rng.standard_normal(500) * 5
        if i % 3 == 1:
            y[249:321] = 0
        if i % 3 == 2:
            y[377:] *= .42
        yield y.tolist()


def issue(name, values):
    if name == "native":
        result = forecast_series(values, step_seconds=3600, horizons=(1, 3, 6))["horizons"]
        return [[result[f"{h * 3600}s"][k] for k in ("estimate", "lower_90", "upper_90")]
                for h in (1, 3, 6)]
    fn = {"IV": dense.forecast, "V": compact.forecast}[name]
    return list(fn(values).values())


def resource_probe(names):
    samples = list(windows())
    walls = {k: [] for k in names}
    cpus = {k: [] for k in names}
    outputs = {k: [] for k in names}
    for i, values in enumerate(samples):
        roster = names[i % len(names):] + names[:i % len(names)]
        for name in roster:
            start = time.perf_counter_ns()
            cpu = time.process_time_ns()
            out = issue(name, values)
            cpus[name].append(time.process_time_ns() - cpu)
            walls[name].append(time.perf_counter_ns() - start)
            outputs[name].append(out)
    # Separately instrument each model on identical lists. Never include
    # tracemalloc overhead in untraced timing.
    report = {}
    for name in names:
        peaks = []
        for idx in (0, 1, 2):
            gc.collect()
            tracemalloc.start()
            issue(name, samples[idx])
            peaks.append(tracemalloc.get_traced_memory()[1])
            tracemalloc.stop()
        digest = hashlib.sha256(json.dumps(outputs[name], allow_nan=False).encode()).hexdigest()
        report[name] = {
            "p50_ms": np.median(walls[name])/1e6,
            "p95_ms": np.quantile(walls[name], .95)/1e6,
            "first_imported_process_ms": walls[name][0]/1e6,
            "cpu_s": sum(cpus[name])/1e9,
            "post_gc_traced_bytes_three_histories": peaks,
            "endpoint_digest": digest,
        }
    norms = np.max(samples, axis=1)
    maximum_deviation = np.max(np.abs(np.asarray(outputs["IV"]) - outputs["V"])
                               / norms[:, None, None])
    return report, maximum_deviation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("refusing to overwrite evidence")
    names = ("native", "IV", "V")
    report, diff = resource_probe(names)
    result = {
        "scope": "Linux single-process deterministic synthetic research mechanics; not operational accuracy",
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "candidate_source_sha256": hashlib.sha256(Path(compact.__file__).read_bytes()).hexdigest(),
        "python": sys.version, "numpy": np.__version__, "machine": platform.machine(),
        "affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "blas_env": {k: os.getenv(k) for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS")},
        "requests_per_model": 36, "distinct_complete_500_slot_histories": 36,
        "endpoints_per_model": 324, "units": "synthetic, nonnegative",
        "max_abs_endpoint_delta_divided_by_request_maximum": diff,
        "methods": report,
        "limitations": "Input-list construction and model/module import excluded. Traced heap is not RSS. No live outcome verification, network I/O, cross-request retention, external certification or calibrated confidence.",
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
