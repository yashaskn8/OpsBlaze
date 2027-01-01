"""Replay disclosed historical filtered and physical-memory controls; not unseen."""

from collections import defaultdict
from pathlib import Path
import argparse
import hashlib
import json
import time

from scripts.genesis19_temporal_eval import replay
from scripts.genesis19_temporal import temporal_hypotheses
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_joint import joint_hypotheses, observational_twins
import numpy as np


def score(rows):
    result = {}
    for key, rr in rows.items():
        exact, tp, fp, fn, seconds = np.asarray(rr).sum(axis=0)
        result[key] = {
            "n": len(rr),
            "exact": int(exact),
            "tp": int(tp),
            "fp": int(fp),
            "fn": int(fn),
            "f1": float(2 * tp / max(2 * tp + fp + fn, 1)),
            "cpu_s": float(seconds),
        }
    ref = np.asarray(rows["A"])[:, 0]
    d = np.asarray(rows["D"])[:, 0] - ref
    draws = np.random.default_rng(7831).choice(d, (4000, len(d))).mean(axis=1)
    result["delta_vs_A"] = {
        "fixed": int(sum(d > 0)),
        "broken": int(sum(d < 0)),
        "paired_interval_pp": (100 * np.quantile(draws, [0.025, 0.975])).tolist(),
    }
    return result


def evaluate(path, only):
    src = Path(__file__).parent / "genesis20_temporal_joint.py"
    out = {
        "scope": "EXPOSED_PAIRED_SIMULATION_REGRESSION_ONLY",
        "candidate_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
        "groups": {},
    }
    inp = hashlib.sha256()
    dig = {}
    rows = defaultdict(lambda: defaultdict(list))
    for family, x, y in replay():
        if family not in only:
            continue
        inp.update(x.tobytes())
        for name, fn in [
            ("XIX", lambda x: temporal_hypotheses(x).edge_lags),
            ("A", lambda x: matched_hypotheses(x).edge_lags),
            ("D", lambda x: joint_hypotheses(x).edge_lags),
        ]:
            t = time.process_time()
            g = fn(x)
            sec = time.process_time() - t
            dig.setdefault(name, hashlib.sha256()).update(str(sorted(g)).encode())
            rows[family][name].append([g == y, len(g & y), len(g - y), len(y - g), sec])
        # Persist every actual partial population. No inferred completion.
        out["groups"] = {k: score(v) for k, v in rows.items()}
        out["inputs_sha256_partial"] = inp.hexdigest()
        out["outputs_sha256_partial"] = {k: v.hexdigest() for k, v in dig.items()}
        path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    a, b, g1, g2 = observational_twins()
    out["equivalence_check"] = {
        "identical_within_1e-12": bool(np.max(np.abs(a - b)) < 1e-12),
        "max_observation_diff": float(np.max(np.abs(a - b))),
        "different_lag_sets": g1 != g2,
    }
    out["complete"] = all(len(rows[f]["D"]) == 80 for f in only)
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--only", nargs="+", default=["downstream_memory", "state"])
    args = p.parse_args()
    evaluate(args.path, args.only)
