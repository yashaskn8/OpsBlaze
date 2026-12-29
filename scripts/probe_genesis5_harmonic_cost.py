"""Controlled resource comparison only, no protected data or accuracy metrics."""
import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc

import numpy as np

from scripts import genesis5_harmonic_state as harmonic
from scripts import genesis5_forecast as compact
from scripts import genesis4_forecast as dense


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    args = p.parse_args()
    if args.output.exists() or platform.system() != "Linux":
        raise ValueError("new Linux evidence path required")
    rng = np.random.default_rng(3371)
    t = np.arange(500)
    histories = [(100+20*np.sin((t+i)*np.pi/12)+rng.normal(0,2,500)).tolist() for i in range(12)]
    models = {"harmonic": harmonic, "compact": compact, "dense": dense}
    methods = tuple(models)
    walls, cpus, peaks, cold = ({k: [] for k in methods} for _ in range(4))
    for i, values in enumerate(histories):
        for k in methods[i%3:] + methods[:i%3]:
            fn = models[k].forecast
            start, cpu = time.perf_counter_ns(), time.process_time_ns()
            result = fn(values)
            walls[k].append((time.perf_counter_ns()-start)/1e6)
            cpus[k].append((time.process_time_ns()-cpu)/1e6)
            if len(result) != 3:
                raise ValueError("incomplete report")
            if i < 3:
                gc.collect()
                tracemalloc.start()
                fn(values)
                peaks[k].append(tracemalloc.get_traced_memory()[1])
                tracemalloc.stop()
    script = """
import importlib,json,math,resource,sys,time
start=time.perf_counter_ns()
fn=importlib.import_module(sys.argv[1]).forecast
after=time.perf_counter_ns()
data=[100+20*math.sin(i*math.tau/24)+5*math.cos(i*math.tau/168) for i in range(500)]
issue=time.perf_counter_ns()
result=fn(data)
end=time.perf_counter_ns()
assert len(result)==3
print(json.dumps(dict(import_ms=(after-start)/1e6,first_request_ms=(end-issue)/1e6,
                      rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
"""
    for i in range(3):
        for k in methods[i:] + methods[:i]:
            start = time.perf_counter_ns()
            row = json.loads(subprocess.check_output([sys.executable, "-c", script, models[k].__name__], text=True))
            cold[k].append(dict(row, startup_to_exit_ms=(time.perf_counter_ns()-start)/1e6))
    with args.output.open("x") as f:
        json.dump(dict(
            scope="controlled synthetic resource mechanics, no score or held evaluation",
            candidate_sha256=hashlib.sha256(Path(harmonic.__file__).read_bytes()).hexdigest(),
            affinity=sorted(os.sched_getaffinity(0)), python=sys.version, numpy=np.__version__,
            single_thread_env={k:os.getenv(k) for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS")},
            independent_windows=12, candidate_static_read_only_geometry_bytes=sum(
                a.nbytes for a in (harmonic._TRANSITION, harmonic._OBSERVE, harmonic._GAINS, harmonic._AHEAD)),
            models={k: dict(warm_p50_ms=statistics.median(walls[k]),
                            warm_p95_ms=float(np.quantile(walls[k], .95)),
                            cpu_total_ms=sum(cpus[k]), warm_wall_ms=walls[k],
                            traced_peak_bytes_first_three=peaks[k],
                            fresh_process_calls=cold[k])
                    for k in methods},
            limitations="Synthetic cost only, fixed source unchanged. Input generation excluded warm timing; separate traced peaks exclude imported read-only geometry. Cold Linux RSS includes interpreter/libraries; OS file cache not flushed. Shared hardware. No claim of production application latency, availability or accuracy.",
        ), f, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
