"""Run frozen CalIt2 label-blind transfer, one clean single-thread interpreter per arm."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

from scripts import genesis3_anomaly, genesis4_anomaly, genesis5_anomaly
from scripts.predict_genesis2_fast_reference import evaluate

ARMS = ("phase_scan", "phase_only", "iv", "signed_root", "marginal", "dual_huber",
        "multivariate_quad", "fixed_conditional", "fast_reference", "fast_reference_gate")


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def score(name, fit, cal, q):
    if name in ARMS[:2]:
        return genesis5_anomaly.predict(fit, cal, q, periods=(48, 336), phase_only=name == "phase_only")
    if name in ARMS[2:4]:
        s, f, h = (genesis4_anomaly if name == "iv" else genesis3_anomaly).predict(fit, cal, q)
        return s, f, {"entry": h}
    _, s, _, f, h, low = evaluate(name, fit, cal, q)
    return s, f, {"entry": h, "release": low}


def _rss_kib():
    # Linux VmHWM = this process lifetime high-water, not traced allocator memory.
    path = Path("/proc/self/status")
    if not path.exists():
        return None
    return int(next(x for x in path.read_text().splitlines() if x.startswith("VmHWM:")).split()[1])


def one(source, digest, directory, arm):
    if sha(source) != digest:
        raise ValueError("feature byte pin does not match")
    records = np.load(source, allow_pickle=False)
    if (not isinstance(records, np.ndarray) or records.dtype.kind not in "fiu"
            or records.shape != (5040, 2) or not np.isfinite(records).all()
            or np.any(records < 0) or np.any(records != np.floor(records))):
        raise ValueError("expected exact chronological two-count panel")
    fit, cal, held = records[:1680], records[1680:2688], records[2688:]
    c, w = time.process_time(), time.perf_counter()
    s, f, param = score(arm, fit, cal, held)
    cpu, wall = time.process_time() - c, time.perf_counter() - w
    rss = _rss_kib()
    if s.shape != (2352,) or f.shape != s.shape or f.dtype != bool or not np.isfinite(s).all():
        raise ValueError("invalid or partial prediction")
    prefixes = []
    for week in range(1, 8):
        c, w = time.process_time(), time.perf_counter()
        k = week * 336
        scores, flags, _ = score(arm, fit, cal, held[:k])
        dt = {"rows": k, "cpu_s": time.process_time() - c, "wall_s": time.perf_counter() - w}
        np.testing.assert_allclose(scores, s[:k], atol=1e-9, rtol=1e-10)
        np.testing.assert_array_equal(flags, f[:k])
        prefixes.append(dt)
    with (directory / (arm + ".npz")).open("xb") as out:
        np.savez(out, scores=s, flags=f)
    with (directory / (arm + ".json")).open("x") as out:
        json.dump(dict(cpu_s=cpu, wall_s=wall, linux_process_peak_rss_kib=rss,
                       fit_cal_issue_prefix_costs=prefixes, parameters=param), out, allow_nan=False)


def run(source, digest, directory):
    if sha(source) != digest:
        raise ValueError("unbound input")
    directory.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
               NUMEXPR_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    scores, flags, costs = [], [], {}
    for arm in ARMS:
        subprocess.run([sys.executable, "-m", "scripts.genesis5_anomaly_replay", str(source), digest,
                        str(directory), "--arm", arm], env=env, check=True)
        with np.load(directory / (arm + ".npz"), allow_pickle=False) as a:
            scores.append(a["scores"])
            flags.append(a["flags"])
        costs[arm] = json.loads((directory / (arm + ".json")).read_text())
    fn = directory / "frozen.npz"
    with fn.open("xb") as f:
        np.savez(f, methods=np.array(ARMS), scores=np.column_stack(scores), flags=np.column_stack(flags))
    body = {"source_feature_sha256": digest, "predictions_sha256": sha(fn), "arms": ARMS,
            "method_costs": costs, "roster": [1680, 1008, 2352], "promotion_eligible": False,
            "protocol_sha256": sha(Path("docs/engineering/titan_genesis_v/W4_PRELOCK.md")),
            "inference_sha256": sha(Path(genesis5_anomaly.__file__)), "runner_sha256": sha(Path(__file__)),
            "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()}
    with (directory / "manifest.json").open("x") as f:
        json.dump(body, f, indent=2, sort_keys=True, allow_nan=False)
    print(body["predictions_sha256"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("sha256")
    p.add_argument("output", type=Path)
    p.add_argument("--arm", choices=ARMS)
    a = p.parse_args()
    if a.arm:
        one(a.source, a.sha256, a.output, a.arm)
    else:
        run(a.source, a.sha256, a.output)
