"""Exposed XVIII simulations; never consumes an independent final panel."""

import hashlib
import json
import platform
import time
from collections import defaultdict
from pathlib import Path
import numpy as np

from scripts.genesis18_delay import full_var
from scripts.genesis18_hidden_guard import controls, DOC
from scripts.genesis18_innovation import innovations
from scripts.genesis18_redteam import reconstruct
from scripts.genesis18_sparse_delay import systems, local_var
from scripts.genesis19_temporal import temporal_hypotheses


def replay():
    seed = json.loads((DOC / "hidden_guard_protocol.json").read_text())["seed"]
    for group, x, truth, _, fixture in controls(seed, audit=True):
        yield group, x, truth
        if group == "downstream_memory":
            for key, white in (("state", False), ("state_white", True)):
                xx, yy = reconstruct(fixture, memory="state", white=white)
                yield key, xx, yy
    seed = json.loads((DOC / "sparse_delay_protocol.json").read_text())["seed"]
    for group, x, truth in systems(seed):
        if group == "serial":
            yield group, x, truth


def summary(rows):
    a = np.asarray(rows)
    exact, tp, fp, fn = map(int, a[:, :4].sum(axis=0))
    latency = a[:, 4]
    return {
        "n": len(a),
        "exact": exact,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp),
        "recall": tp / (tp + fn),
        "f1": 2 * tp / (2 * tp + fp + fn),
        "cpu_s": float(latency.sum()),
        "cpu_ms_p50_p95_p99": (1000 * np.quantile(latency, [0.5, 0.95, 0.99])).tolist(),
    }


def evaluate():
    methods = {
        "innovations": innovations,
        "sparse": local_var,
        "dense": full_var,
        "time_profile": lambda data: temporal_hypotheses(data).edge_lags,
    }
    rows = defaultdict(lambda: defaultdict(list))
    digest = {key: hashlib.sha256() for key in methods}
    inputs = hashlib.sha256()
    for group, x, truth in replay():
        inputs.update(x.tobytes())
        for key, fit in methods.items():
            start = time.process_time()
            z = fit(x)
            cpu = time.process_time() - start
            tps, fps, fns = len(z & truth), len(z - truth), len(truth - z)
            rows[group][key].append([int(z == truth), tps, fps, fns, cpu])
            digest[key].update(str(sorted(z)).encode())
    out = {}
    for group, rr in rows.items():
        ref = np.asarray(rr["innovations"])[:, 0]
        delta = np.asarray(rr["time_profile"])[:, 0] - ref
        draw = np.random.default_rng(1985).integers(len(ref), size=(4000, len(ref)))
        out[group] = {
            "methods": {k: summary(v) for k, v in rr.items()},
            "fixed": int(sum(delta > 0)),
            "broken": int(sum(delta < 0)),
            "delta_exact_interval_pp": (
                100 * np.quantile(delta[draw].mean(axis=1), [0.025, 0.975])
            ).tolist(),
        }
    return {
        "classification": "EXPOSED_REGRESSION_ONLY",
        "panels": out,
        "raw_inputs_sha256": inputs.hexdigest(),
        "predictions_sha256": {k: v.hexdigest() for k, v in digest.items()},
        "platform": platform.platform(),
        "numpy": np.__version__,
        "python": platform.python_version(),
        "candidate_source_sha256": hashlib.sha256(
            Path("scripts/genesis19_temporal.py").read_bytes()
        ).hexdigest(),
        "notes": [
            "Scores entire estimated visible cross-series directed lag set. Self-memory excluded.",
            "Observational hypotheses, no causal-effect/identity, latent-mechanism or production certification.",
            "Counts of historical, corrected and white persistence arms use matched innovations and are not independent populations.",
        ],
    }


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps(evaluate(), indent=2) + "\n", encoding="utf-8")
