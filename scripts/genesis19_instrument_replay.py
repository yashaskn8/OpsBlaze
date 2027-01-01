"""Exposed paired Genesis XVIII diagnostics, not new graph or external accuracy."""

import hashlib
import json
import time
from collections import defaultdict
from statistics import NormalDist

import numpy as np

from scripts.genesis18_hidden import DOC, fresh, visible
from scripts.genesis18_hidden_guard import challenge_edges, controls, twins
from scripts.genesis19_instrument import InstrumentContract, assess_edge


def _ols(a, y):
    x = a - np.mean(a)
    y = y - np.mean(y)
    b = np.dot(x, y) / np.dot(x, x)
    moments = x * (y - b * x)
    centered = moments - moments.mean()
    n = len(x)
    w = int(n ** (1 / 3))
    cov = centered @ centered
    for lag in range(1, w + 1):
        cov += 2 * (1 - lag / (w + 1)) * (centered[lag:] @ centered[:-lag])
    d = NormalDist().inv_cdf(0.995) * np.sqrt(max(0.0, cov)) / np.dot(x, x)
    return b, b - d, b + d


def _status(lo, hi, margin):
    if lo > margin:
        return "conditional_material_positive"
    if hi < -margin:
        return "conditional_material_negative"
    if -margin <= lo and hi <= margin:
        return "conditional_within_margin"
    return "unresolved"


def evaluate():
    seed = lambda s: json.loads((DOC / s).read_text())["seed"]
    graph = defaultdict(lambda: [0, 0, 0, 0, 0])
    observed = defaultdict(list)
    latency = []
    digest = hashlib.sha256()
    margin = 0.15

    def graph_row(family, x, g):
        p = visible(x)
        q = p - challenge_edges(x, p)
        v = graph[family]
        v[0] += 1
        v[1] += int(p == g)
        v[2] += int(q == g)
        v[3] += len(p - g)
        v[4] += len(g - p)

    for family, x, g, _ in fresh(seed("innovation_protocol.json"), audit=True):
        if family == "hidden":
            graph_row("historical", x, g)
    for family, x, g, _, fixture in controls(
        seed("hidden_guard_protocol.json"), audit=True
    ):
        graph_row(family, x, g)
        raw, rhos, edges, perm = fixture
        # Additional design metadata; not discoverable from production topology.
        # Predeclared source, target, exclusive upstream probe and aligned lag.
        # Comparators receive exactly the same narrowed query and timeline.
        pos = {int(j): i for i, j in enumerate(perm)}
        links = {(u, v): (k, w) for u, v, k, w in edges}
        k, b = links.get((1, 2), (None, 0.0))
        if k is None:
            k = links[0, 2][0] - links[0, 1][0]
        j = links[3, 1][0]
        t = np.arange(k + j, len(x))
        a = x[t - k, pos[1]]
        y = x[t, pos[2]]
        z = x[t - k - j, pos[3]]
        # Filtering breaks the pre-registered physical observation contract.
        # Misdeclaring such a contract would not be detected by the instrument.
        contract = InstrumentContract(
            "fixture-independent-upstream",
            family,
            k,
            k + j,
            True,
            True,
            True,
            True,
            family != "downstream_memory",
        )
        start = time.perf_counter_ns()
        iv = assess_edge(a, y, instrument=z, contract=contract, margin=margin)
        latency.append((time.perf_counter_ns() - start) / 1e6)
        bo, lo, hi = _ols(a, y)
        os = _status(lo, hi, margin)
        want = _status(b, b, margin)
        inside = any(
            (l is None or l <= b) and (h is None or b <= h) for l, h in iv["effect_set"]
        )
        line = dict(
            want=want,
            ols=os,
            iv=iv["status"],
            ols_abs_error=abs(bo - b),
            iv_abs_error=None
            if iv["conditional_point"] is None
            else abs(iv["conditional_point"] - b),
            iv_covered=inside,
            ols_covered=lo <= b <= hi,
            dependence=iv["secondary"] == "unexplained_source_residual_dependence",
        )
        observed[family].append(line)
        digest.update(f"{family}|{want}|{os}|{iv['status']}\n".encode())
    panel = {}
    rng = np.random.default_rng(19001)
    for name, rows in observed.items():
        item = {}
        n = len(rows)
        for method in ("ols", "iv"):
            complete = [r for r in rows if r[method] != "unresolved"]
            correct = sum(r[method] == r["want"] for r in rows)
            errors = [
                r[method + "_abs_error"]
                for r in rows
                if r[method + "_abs_error"] is not None
            ]
            item[method] = {
                "correct": correct,
                "wrong": len(complete) - correct,
                "unresolved": n - len(complete),
                "estimated_points": len(errors),
                "mean_absolute_error": float(np.mean(errors)) if errors else None,
                "interval_includes_truth": int(
                    sum(r[method + "_covered"] for r in rows)
                ),
            }
        delta = np.array(
            [int(r["iv"] == r["want"]) - int(r["ols"] == r["want"]) for r in rows]
        )
        item["paired_unconditional_delta_ci95"] = np.quantile(
            delta[rng.integers(n, size=(4000, n))].mean(axis=1), [0.025, 0.975]
        ).tolist()
        item["source_residual_dependence_flags"] = sum(r["dependence"] for r in rows)
        panel[name] = item
    aa, bb, do1, do2 = twins(431)
    return dict(
        baseline="089b70b7f22f976e984bafcd33697d25130aa318",
        scope="EXPOSED_REGRESSION_ONLY",
        graph_columns=[
            "n",
            "xviii_exact",
            "rejected_deletion_exact",
            "xviii_extra",
            "xviii_missing",
        ],
        graph=graph,
        graph_predictions_changed=0,
        instrument_query=panel,
        twin_max_numeric_difference=float(np.max(np.abs(aa - bb))),
        twin_different_responses=[do1, do2],
        decision_sha256=digest.hexdigest(),
        latency_ms=dict(
            zip(
                ["p50", "p95", "p99"],
                np.percentile(latency, [50, 95, 99]).tolist(),
                strict=True,
            )
        ),
    )


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True, indent=2))
