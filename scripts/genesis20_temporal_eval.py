"""Matched historical replay. These public simulation panels are not fresh."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import runpy
import time

import numpy as np

from scripts.genesis18_delay import full_var
from scripts.genesis18_innovation import innovations
from scripts.genesis18_sparse_delay import local_var
from scripts.genesis19_temporal import temporal_hypotheses
from scripts.genesis19_temporal_eval import replay
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_local import arbitrate

ROOT = Path(__file__).resolve().parents[1]


def systems(panel):
    if panel == "xviii":
        yield from replay()
    else:
        path = ROOT / "docs/engineering/genesis_xix/independent/data/freeze.py"
        for family, _, x, truth in runpy.run_path(str(path))["temporal"]():
            yield family, x, set(map(tuple, truth))


def summarize(rr):
    a = np.asarray(rr, dtype=float)
    exact, tp, fp, fn = map(int, a[:, :4].sum(axis=0))
    return dict(
        n=len(a),
        exact=exact,
        tp=tp,
        fp=fp,
        fn=fn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        cpu_s=float(a[:, 4].sum()),
        cpu_ms_median=float(np.median(a[:, 4]) * 1000),
    )


def evaluate(panel, only=None, local=False):
    records = defaultdict(lambda: defaultdict(list))
    inp = hashlib.sha256()
    ds = {}
    for fam, x, y in systems(panel):
        if only and fam not in only:
            continue
        inp.update(x.tobytes())
        methods = [
            ("XVIII", innovations),
            ("local_var", local_var),
            ("dense_var", full_var),
            ("XIX", lambda d: temporal_hypotheses(d).edge_lags),
            ("XX", lambda d: matched_hypotheses(d).edge_lags),
        ]
        if local:
            methods.append(("XX_local", lambda d: arbitrate(d).edge_lags))
        for label, fn in methods:
            t = time.process_time()
            result = fn(x)
            sec = time.process_time() - t
            ds.setdefault(label, hashlib.sha256()).update(str(sorted(result)).encode())
            row = [result == y, len(result & y), len(result - y), len(y - result), sec]
            for group in (fam, "total"):
                records[group][label].append(row)
    groups = {}
    for f, methods in records.items():
        a = np.asarray(methods["XX"])[:, 0] - np.asarray(methods["XIX"])[:, 0]
        draws = np.random.default_rng(21128).choice(a, size=(4000, len(a))).mean(axis=1)
        groups[f] = {
            "methods": {k: summarize(v) for k, v in methods.items()},
            "exact_vs_xix": {
                "fixed": int(sum(a > 0)),
                "broken": int(sum(a < 0)),
                "paired_bootstrap_95_pp": (
                    100 * np.quantile(draws, [0.025, 0.975])
                ).tolist(),
            },
        }
    return {
        "scope": "Exposed simulated historical panel, not an independent or natural evaluation.",
        "panel": panel,
        "source_sha256": hashlib.sha256(
            (ROOT / "scripts/genesis20_temporal.py").read_bytes()
        ).hexdigest(),
        "local_sha256": hashlib.sha256(
            (ROOT / "scripts/genesis20_temporal_local.py").read_bytes()
        ).hexdigest()
        if local
        else None,
        "base": "61c4666a9cd7e175021cec8d95e735da6501b637",
        "input_sha256": inp.hexdigest(),
        "predictions_sha256": {k: v.hexdigest() for k, v in ds.items()},
        "groups": groups,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("panel", choices=("xviii", "xix"))
    p.add_argument("output", type=Path)
    p.add_argument("--only", nargs="+")
    p.add_argument(
        "--local",
        action="store_true",
        help="also compare the missingness-local arbiter",
    )
    a = p.parse_args()
    a.output.write_text(
        json.dumps(evaluate(a.panel, a.only, a.local), indent=2) + "\n", encoding="utf8"
    )
