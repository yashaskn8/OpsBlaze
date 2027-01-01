"""Declared synthetic mixed-source controls; no independent or natural claim."""

from pathlib import Path
from collections import defaultdict
import argparse
import hashlib
import json
import time
import numpy as np
from scripts.genesis20_temporal import (
    _clock_innovations,
    _lag_views,
    matched_hypotheses,
)
from scripts.genesis20_temporal_hierarchy import prepare_paired, hierarchical_hypotheses
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_paired import paired_evidence
from scripts.genesis20_temporal_unified import unified_hypotheses


def systems(seed=9391, count=12):
    rng = np.random.default_rng(seed)
    for i in range(count):
        n, d = 1080, 5
        x = np.zeros((n, d))
        noise = rng.normal(size=(n, d))
        z = rng.normal(size=n)
        ar = rng.uniform(0.24, 0.48, d)
        rho = rng.uniform(-0.5, 0.5, d)
        for k in range(1, n):
            noise[k] += rho * noise[k - 1]
            z[k] += 0.51 * z[k - 1]
        edges = [(0, 2, 2), (1, 2, 4), (2, 3, 1), (3, 4, 3)]
        if i % 2:
            edges.append((0, 1, 2))
        weight = rng.uniform(0.62, 0.97, len(edges)) * rng.choice([-1, 1], len(edges))
        for t in range(6, n):
            x[t] = noise[t] + ar * x[t - 1]
            x[t, 0] += 0.97 * z[t - 1]
            x[t, 1] -= 1.15 * z[t - 3]
            for (u, v, k), b in zip(edges, weight, strict=True):
                x[t, v] += b * x[t - k, u]
        pa = z + rng.normal(size=n) * 0.65
        pb = z + rng.normal(size=n) * 0.55
        exp = x.copy()
        poles = tuple(rng.uniform(0.35, 0.74, 2))
        for j, phi in zip((0, 1), poles, strict=True):
            for t in range(1, n):
                exp[t, j] = phi * exp[t - 1, j] + (1 - phi) * x[t, j]
        raw = x[:, [0, 1]].copy()
        raw[rng.random(raw.shape) < 0.15] = np.nan
        exp[rng.random(exp.shape) < 0.03] = np.nan
        pa[rng.random(n) < 0.06] = np.nan
        pb[rng.random(n) < 0.06] = np.nan
        keep = np.flatnonzero(rng.random(n) > 0.05)
        yield exp[keep], raw[keep], pa[keep], pb[keep], keep, poles, set(edges)


def evaluate(path):
    counts = defaultdict(lambda: [0, 0, 0, 0, 0.0])
    inp = hashlib.sha256()
    outputs = {}
    adjusted = 0
    unresolved = 0
    n = 0
    for x, raw, pa, pb, t, poles, y in systems():
        kw = dict(
            timestamps=t,
            raw_timestamps=t,
            evidence_verified=True,
            declared_poles=poles,
            recurrence_verified=True,
        )
        pre = prepare_paired(x, raw, (0, 1), **kw)

        def avg_baseline(dense, pa=pa, pb=pb, pre=pre, x=x, t=t):
            two = np.column_stack([pa, pb])
            mask = np.isfinite(two)
            den = mask.sum(1)
            avg = np.divide(
                np.where(mask, two, 0.0).sum(1),
                den,
                out=np.full(len(two), np.nan),
                where=den > 0,
            )
            xx = np.column_stack([pre.values, avg])
            dim = x.shape[1]
            h = _lag_views(xx, t, 1.0, 8)
            if not dense:
                return frozenset(
                    e for e in _clock_innovations(h, 6) if max(e[0], e[1]) < dim
                )
            out = set()
            for v in range(dim):
                g = _dense(h, 6, v)
                if g is not None:
                    out.update(e for e in g[0] if e[0] < dim)
            return frozenset(out)

        def new(x=x, pa=pa, pb=pb, t=t, raw=raw, kw=kw):
            nonlocal adjusted, unresolved
            r = unified_hypotheses(
                x,
                pa,
                pb,
                view_a_timestamps=t,
                view_b_timestamps=t,
                raw=raw,
                channel=(0, 1),
                replicate_scope_verified=True,
                state_scope_verified=True,
                noninformative_missingness=True,
                **kw,
            )
            adjusted += len(r.adjusted_targets)
            unresolved += len(r.unresolved_targets)
            return r.edge_lags

        methods = [
            ("A", lambda x=x, t=t: matched_hypotheses(x, timestamps=t).edge_lags),
            (
                "C",
                lambda x=x, raw=raw, t=t: paired_evidence(
                    x,
                    raw,
                    (0, 1),
                    timestamps=t,
                    raw_timestamps=t,
                    evidence_verified=True,
                ).edge_lags,
            ),
            (
                "E",
                lambda x=x, raw=raw, kw=kw: hierarchical_hypotheses(
                    x, raw, (0, 1), **kw
                ).edge_lags,
            ),
            ("mean_proxy_innovations", lambda avg=avg_baseline: avg(False)),
            ("mean_proxy_dense", lambda avg=avg_baseline: avg(True)),
            ("F", new),
        ]
        for a in (x, raw, pa, pb, t):
            inp.update(a.tobytes())
        for label, fn in methods:
            pt = time.process_time()
            g = fn()
            sec = time.process_time() - pt
            outputs.setdefault(label, hashlib.sha256()).update(str(sorted(g)).encode())
            vals = [int(g == y), len(g & y), len(g - y), len(y - g), sec]
            counts[label] = [a + b for a, b in zip(counts[label], vals, strict=True)]
        n += 1
        path.write_text(
            json.dumps(
                dict(
                    scope="disclosed authored mixed-source systems only",
                    n=n,
                    columns=["exact", "tp", "fp", "fn", "cpu_s"],
                    scores=dict(counts),
                    adjusted_targets=adjusted,
                    unresolved_targets=unresolved,
                    input_sha256=inp.hexdigest(),
                    prediction_sha256={k: v.hexdigest() for k, v in outputs.items()},
                ),
                indent=2,
            )
            + "\n"
        )
    return counts


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    evaluate(p.parse_args().path)
