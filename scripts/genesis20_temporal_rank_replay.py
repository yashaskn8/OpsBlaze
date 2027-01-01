"""Disclosed controlled comparison of the pinned prior temporal implementation."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import numpy as np
from backend.investigator.temporal_latent import discover_multilag_edges

BASE_SHA = "114f2f0611ed11dfe4b4d18ea40b7f3115b352561a2aa42731812a1523913b1b"


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def evaluate(baseline):
    if digest(baseline) != BASE_SHA:
        raise ValueError(
            "Baseline source does not match the frozen known repository version"
        )
    name = "temporal_baseline"
    spec = importlib.util.spec_from_file_location(name, baseline)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    rng = np.random.default_rng(290173)
    rows = {}
    for mode in ("quantized_null", "quantized_delayed", "continuous_delayed"):
        old = []
        new = []
        inps = hashlib.sha256()
        for case in range(128):
            x = (
                rng.integers(0, 2, size=(96, 3)).astype(float)
                if mode.startswith("quantized")
                else rng.normal(size=(96, 3))
            )
            truth = set()
            if mode != "quantized_null":
                k = 1 + case % 3
                truth = {(0, 1, k)}
                if mode.startswith("quantized"):
                    x[k:, 1] = np.where(
                        rng.random(len(x) - k) < 0.82, x[:-k, 0], 1 - x[:-k, 0]
                    )
                else:
                    x[k:, 1] += 0.88 * x[:-k, 0]
            inps.update(x.tobytes())
            for out, fn in (
                (old, m.discover_multilag_edges),
                (new, discover_multilag_edges),
            ):
                r = fn(x, max_lag=3, check_nonlinear=True)
                g = {(u, v, k) for (u, v), ls in r.edge_lags.items() for k in ls}
                out.append(
                    [
                        g == truth,
                        len(g & truth),
                        len(g - truth),
                        len(truth - g),
                        tuple(sorted(g)),
                    ]
                )

        def score(a):
            q = np.asarray([v[:4] for v in a])
            return list(map(int, q.sum(0)))

        delta = [int(nn[0]) - int(o[0]) for o, nn in zip(old, new, strict=True)]
        rows[mode] = dict(
            n=len(old),
            columns=["exact", "tp", "fp", "fn"],
            baseline=score(old),
            fixed=score(new),
            paired_fixed=delta.count(1),
            paired_broken=delta.count(-1),
            changed_graphs=sum(nn[-1] != o[-1] for o, nn in zip(old, new, strict=True)),
            input_sha256=inps.hexdigest(),
        )
    return dict(
        scope="disclosed authored simulation diagnostics only",
        baseline_sha256=digest(baseline),
        candidate_sha256=digest(Path("backend/investigator/temporal_latent.py")),
        results=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    a.output.write_text(json.dumps(evaluate(a.baseline), indent=2) + "\n")
