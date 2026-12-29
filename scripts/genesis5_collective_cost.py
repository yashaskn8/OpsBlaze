"""Shared-input cost audit; controlled mechanics, never real incident accuracy."""
import json
import statistics
import time
import tracemalloc

import numpy as np

from scripts import genesis5_collective as w


def heads(ref, decision):
    # This deterministic FULLY OBSERVED control has no missing capture marker.
    x = np.concatenate([w._read(ref, 120), w._read(decision, 60)])
    return w._strengths(x.reshape(9, 20, 6).sum(axis=1))[0]


def candidate(ref, dec):
    combined, _ = w._reduce(heads(ref, dec))
    return w._at(combined["candidate"])


def matched(ref, dec):
    return w._flat(heads(ref, dec))


def max_family(ref, dec):
    full = heads(ref, dec)
    family = []
    for source in w.SOURCES:
        levels = [w._logrank(v) for (s, _), v in full.items() if s == source]
        if levels:
            family.append(w._logrank(np.maximum.reduce(levels)))
    return w._at(w._logrank(np.maximum.reduce(family)))


def measure(fn, args):
    # All methods use identical 180 x 6 counts in one warmed interpreter.
    fn(*args)
    rounds = 31
    durations = []
    cpu = time.process_time()
    for _ in range(rounds):
        start = time.perf_counter()
        fn(*args)
        durations.append((time.perf_counter() - start) * 1e3)
    cpu_ms = (time.process_time() - cpu)*1e3/rounds
    tracemalloc.start()
    try:
        fn(*args)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return dict(calls=rounds, cpu_ms_per_call=cpu_ms, p50_ms=statistics.median(durations),
                p95_ms=float(np.quantile(durations, .95)), peak_python_traced_bytes=peak)


def main():
    rng = np.random.default_rng(142233)
    panel = np.zeros((180, 6))
    for n, e, k in ((0, 1, 4), (2, 3, 5)):
        panel[:, n] = rng.poisson(20, 180)
        panel[:, k] = rng.binomial(panel[:, n].astype(int), .85)
        panel[:, e] = rng.binomial(panel[:, k].astype(int), .07)
    ref, dec = panel[:120], panel[120:]
    s = w.score(ref, dec)["scores"]
    scores = {"candidate": candidate(ref, dec), "matched_single": matched(ref, dec),
              "max_family": max_family(ref, dec)}
    if any(abs(s[k]-v) > 1e-14 for k,v in scores.items()):
        raise ValueError("timed decision differs from common scorer")
    run = {"candidate": candidate, "matched_single": matched, "max_family": max_family,
           "all_18_arms": w.score}
    results = {k: measure(fn, (ref, dec)) for k, fn in run.items()}
    results["both_native_profiles"] = measure(w.native, (dec,))
    print(json.dumps({"scope": "fully observed controlled resource parity; no labels or accuracy",
                      "timing": "warmed interpreter; one CPU BLAS thread; peak is Python-traced, not RSS",
                      "shape": [180, 6], "seed": 142233, "arms": len(s), "results": results},
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
