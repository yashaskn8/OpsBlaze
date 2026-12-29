"""Fresh interpreter + import + *one* forecast. No module preloading or GPU.

Linux getrusage high-water RSS includes interpreter/libraries and is distinct
from per-request traced allocations. OS filesystem caches are not flushed.
"""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

_CHILD = """
import importlib, json, math, resource, sys, time
name = sys.argv[1]
start = time.perf_counter_ns()
if name == "native":
    fn = importlib.import_module("backend.security_forecasting").forecast_series
else:
    fn = importlib.import_module("scripts.genesis"+("4" if name=="IV" else "5")+"_forecast").forecast
after_import = time.perf_counter_ns()
series = [120 + 20*math.sin(t*math.tau/24) + 5*math.cos(t*math.tau/168) for t in range(500)]
start_issue = time.perf_counter_ns()
out = fn(series, step_seconds=3600, horizons=(1,3,6))["horizons"] if name == "native" else fn(series)
if len(out) != 3:
    raise ValueError("all horizons required")
end = time.perf_counter_ns()
print(json.dumps(dict(import_ms=(after_import-start)/1e6, first_call_ms=(end-start_issue)/1e6,
                      total_process_cpu_s=time.process_time(), peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists() or platform.system() != "Linux":
        raise ValueError("new output path and Linux RSS units required")
    methods = ("native", "IV", "V")
    table = {name: [] for name in methods}
    for repeat in range(3):
        for name in methods[repeat:] + methods[:repeat]:
            t = time.perf_counter_ns()
            raw = subprocess.check_output([sys.executable, "-c", _CHILD, name], text=True)
            elapsed = (time.perf_counter_ns() - t) / 1e6
            info = json.loads(raw)
            table[name].append(dict(info, parent_process_to_exit_ms=elapsed))
    with args.output.open("x") as stream:
        json.dump({
            "scope": "new interpreter process imports only the chosen method, builds the same 500-hour synthetic input, issues one request, exits; not installed HTTP API latency or field accuracy",
            "candidate_source_sha256": hashlib.sha256(Path("scripts/genesis5_forecast.py").read_bytes()).hexdigest(),
            "affinity": sorted(os.sched_getaffinity(0)), "blas_env": os.getenv("OPENBLAS_NUM_THREADS"),
            "rotated_fresh_processes": table, "os_cache": "not flushed",
        }, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
