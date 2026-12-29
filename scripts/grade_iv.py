"""Shared custody checks for the offline Genesis IV studies."""

import hashlib
import json
import platform
import time
import tracemalloc
from pathlib import Path

import numpy as np

DOCS = Path("docs/engineering/titan_genesis_iv")
PLAN = DOCS / "recheck_protocol.json"
PIN = "c9cf56310ddf1836878b94f172cc86ac1c9591f0a0a7fc5cad3d0fc18b3e5c33"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(path):
    return digest(Path(path).read_bytes().replace(b"\r\n", b"\n"))


def check():
    if source(PLAN) != PIN:
        raise ValueError("protocol changed")
    plan = json.loads(PLAN.read_text(encoding="utf8"))
    for path, expected in plan["methods"].items():
        if source(path) != expected:
            raise ValueError("changed candidate")
    return plan


def data(name):
    file = Path(".venv" if name.startswith("g3-") else ".venv/g4") / name
    if digest(file.read_bytes()) != check()["data"][name]:
        raise ValueError("input mismatch")
    return file


def encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, default=lambda x: x.item()).encode()


def save(name, grader, predictions, results):
    evidence = dict(protocol=PIN, grader=source(grader), shared=source(__file__),
                    python=platform.python_version(), numpy=np.__version__, system=platform.system(),
                    prediction_sha256=predictions, results=results)
    # Validate the whole payload before creating a write-once receipt.
    text = json.dumps(json.loads(encoded(evidence)), indent=2)
    with (DOCS / (name + ".json")).open("x", encoding="utf8") as dst:
        dst.write(text + "\n")


def memory(fn, *args):
    tracemalloc.start()
    try:
        fn(*args)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


class Timer:
    def __init__(self):
        self.cpu = 0.
        self.times = []

    def run(self, fn, *args):
        cpu, wall = time.process_time(), time.perf_counter()
        result = fn(*args)
        self.times.append((time.perf_counter() - wall) * 1000)
        self.cpu += time.process_time() - cpu
        return result

    def report(self):
        return dict(cpu_s=self.cpu, first_ms=self.times[0], calls=len(self.times),
                    p50_ms=np.median(self.times), p95_ms=np.percentile(self.times, 95))
