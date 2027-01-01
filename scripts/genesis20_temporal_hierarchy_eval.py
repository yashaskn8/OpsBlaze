"""Disclosed synthetic stress family; never independent accuracy or live incidents."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import numpy as np
from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_paired import paired_evidence


def systems(seed=791467, nplants=16):
    rng = np.random.default_rng(seed)
    for _ in range(nplants):
        n, d = 700, 6
        raw = np.zeros((n, d))
        eta = rng.normal(size=(n, d))
        a = rng.uniform(0.25, 0.55, d)
        rho = rng.uniform(-0.6, 0.6, d)
        for t in range(1, n):
            eta[t] += rho * eta[t - 1]
        edges = [
            (0, 1, int(rng.integers(1, 4))),
            (1, 2, int(rng.integers(1, 4))),
            (2, 4, 2),
            (2, 4, 4),
            (3, 5, 1),
        ]
        coeffs = rng.choice([-1, 1], len(edges)) * rng.uniform(0.55, 0.95, len(edges))
        for t in range(6, n):
            raw[t] = eta[t] + a * raw[t - 1]
            for (u, v, k), b in zip(edges, coeffs, strict=True):
                raw[t, v] += b * raw[t - k, u]
        poles = tuple(rng.uniform(0.42, 0.77, 2))
        exp = raw.copy()
        for j, f in zip((1, 2), poles, strict=True):
            for t in range(1, n):
                exp[t, j] = f * exp[t - 1, j] + (1 - f) * raw[t, j]
        masked = raw[:, [1, 2]].copy()
        masked[rng.random(masked.shape) < 0.18] = np.nan
        exp[rng.random(exp.shape) < 0.04] = np.nan
        keep = np.arange(n)[rng.random(n) > 0.06]
        yield exp[keep], masked[keep], keep, raw[keep], poles, set(edges)


def evaluate(output):
    totals = defaultdict(lambda: [0, 0, 0, 0])
    data = hashlib.sha256()
    dig = {}
    admitted = 0
    derived = 0
    wrong_raw = 0
    max_error = 0.0
    rows = []
    for x, raw, t, gold, poles, truth in systems():
        data.update(x.tobytes())
        data.update(raw.tobytes())
        data.update(t.tobytes())
        kw = dict(timestamps=t, raw_timestamps=t, evidence_verified=True)
        c = paired_evidence(x, raw, (1, 2), **kw)
        prepare = prepare_paired(
            x, raw, (1, 2), **kw, declared_poles=poles, recurrence_verified=True
        )
        e = hierarchical_hypotheses(
            x, raw, (1, 2), **kw, declared_poles=poles, recurrence_verified=True
        )
        a = matched_hypotheses(x, timestamps=t).edge_lags
        ar = matched_hypotheses(prepare.values, timestamps=t).edge_lags
        methods = {
            "A_observation_only": a,
            "C_measured_raw_only": c.edge_lags,
            "native_same_info": prepare.edge_lags,
            "A_same_info": ar,
            "E": e.edge_lags,
        }
        admitted += int(e.state == "conditional_export_inverse")
        derived += sum(e.derived_counts)
        obs = np.isfinite(prepare.values[:, [1, 2]])
        if prepare.paired_channels:
            error = np.abs(prepare.values[:, [1, 2]][obs] - gold[:, [1, 2]][obs])
            wrong_raw += int(sum(error > 1.0e-8))
            max_error = max(max_error, float(np.max(error, initial=0)))
        row = {}
        for k, g in methods.items():
            dig.setdefault(k, hashlib.sha256()).update(str(sorted(g)).encode())
            vals = [int(g == truth), len(g & truth), len(g - truth), len(truth - g)]
            totals[k] = [a + b for a, b in zip(totals[k], vals, strict=True)]
            row[k] = vals
        rows.append(row)
        result = {
            "scope": "disclosed authored synthetic stress, not independent qualification",
            "n": len(rows),
            "columns": ["exact", "tp", "fp", "fn"],
            "totals": dict(totals),
            "admitted": admitted,
            "derived_count": derived,
            "wrong_raw_values_gt_1e-8": wrong_raw,
            "max_raw_error": max_error,
            "input_sha256": data.hexdigest(),
            "prediction_sha256": {k: v.hexdigest() for k, v in dig.items()},
            "source_sha256": hashlib.sha256(
                (Path(__file__).parent / "genesis20_temporal_hierarchy.py").read_bytes()
            ).hexdigest(),
        }
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    evaluate(a.output)
