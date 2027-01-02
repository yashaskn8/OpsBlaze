"""Rerun frozen serial phase design with genuine common-clock intervals."""

import asyncio
import hashlib
import json
import time
from pathlib import Path

import benchmark as b
from bench_env import SOURCE, output_dir

out = output_dir() / "serial-timed"
out.mkdir(exist_ok=True)
b.OUT = out
b.N = 12
orig = b.real_call


def timed(service, i):
    start = time.perf_counter_ns()
    r = orig(service, i)
    r["span_start_ns"] = start
    r["span_end_ns"] = time.perf_counter_ns()
    return r


b.real_call = timed
(out / "manifest.json").write_text(
    json.dumps(
        {
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "source_identity": SOURCE,
            "N": b.N,
            "phases": b.PHASES,
            "latency_threshold_ms": b.LATENCY_LIMIT,
            "error_threshold": b.ERROR_LIMIT,
            "clock_scope": "same-process-monotonic-perf_counter_ns",
        },
        indent=2,
    )
)
asyncio.run(b.run())
