"""Paired low-observability controls, with route ambiguity measured separately."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from backend.investigator.low_obs_rca import invert_path_delays
from scripts.genesis18_enterprise_rcaeval import OUT, summary


def incidence(rng, family, n):
    """Random paths traversing ring segments, mesh, two tiers or tree ancestors."""
    routes = np.zeros((3 * n, n))
    for row in routes:
        start = rng.integers(n)
        if family == "ring":
            nodes = (start + np.arange(rng.integers(1, n // 2 + 1))) % n
        elif family == "mesh":
            nodes = rng.choice(n, rng.integers(2, min(n, 7)), replace=False)
        elif family == "tiered":
            nodes = [rng.integers(n // 2), rng.integers(n // 2, n)]
        else:
            nodes = [start]
            while start > 0:
                start = (start - 1) // 2
                nodes.append(start)
        row[nodes] = 1.0
    return routes


def localize(routes, delay, metric):
    direct = metric / max(1e-9, metric.max())
    fit = invert_path_delays(routes, delay)
    profile = np.array([fit.get(i, 0.0) for i in range(len(metric))])
    joint = profile + 0.12 * direct if fit else direct.copy()
    out = {}
    for method, score in (("symptom", direct), ("profile", profile), ("joint", joint)):
        order = np.argsort(-score, kind="stable").tolist()
        group = set(np.flatnonzero(score >= 0.90 * score.max()).tolist())
        if method != "symptom":
            # Direct changes are symptoms, so never resolve exact route aliases from them.
            for index in tuple(group):
                aliased = np.all(routes == routes[:, index, None], axis=0)
                group.update(np.flatnonzero(aliased).tolist())
        out[method] = (order, group)
    return out


def run(seed):
    rng = np.random.default_rng(seed)
    results = {}
    for family in ("ring", "mesh", "tiered", "tree"):
        table = {}
        for _ in range(48):
            n = int(rng.integers(8, 22))
            routes = incidence(rng, family, n)
            root = int(rng.integers(n))
            rival = (root + int(rng.integers(1, n))) % n
            amplitude = rng.uniform(0.3, 3.0)
            nuisance = np.abs(rng.standard_t(3, size=n)) * 0.2
            nuisance[root] *= 0.15
            alternate = routes.copy()
            alternate[:, rival] = routes[:, root]
            common = np.abs(rng.standard_t(3, size=len(routes))) * 0.25
            missing = rng.random(len(routes)) < 0.28
            for kind, a, keep in (
                ("complete", routes, slice(None)),
                ("missing", routes, missing),
                ("aliased", alternate, slice(None)),
            ):
                delay = (amplitude * a[:, root] + common)[keep]
                observed = a[keep]
                symptom = nuisance + (observed.T @ delay) / np.maximum(
                    1.0, observed.sum(axis=0)
                )
                for method, (order, group) in localize(
                    observed, delay, symptom
                ).items():
                    table.setdefault((kind, method), []).append(
                        (order.index(root) + 1, root in group, len(group))
                    )
        results[family] = {}
        for (kind, method), rows in table.items():
            ranks, hits, widths = zip(*rows, strict=True)
            results[family].setdefault(kind, {})[method] = {
                **summary(ranks),
                "set_covered": sum(hits),
                "avg_width": round(float(np.mean(widths)), 3),
                "singletons": sum(w == 1 for w in widths),
                "wrong_singletons": sum(w == 1 and not h for _, h, w in rows),
            }
    return results


if __name__ == "__main__":
    key = "low_obs_network_xviii1"
    seed = json.loads(Path(".venv/g18/seeds.json").read_text())[key]
    pin = json.loads((OUT / "design.json").read_text())["seed_commitments_sha256"][key]
    if hashlib.sha256(seed.encode()).hexdigest() != pin:
        raise ValueError("seed mismatch")
    with threadpool_limits(1):
        start = time.perf_counter()
        data = run(int(seed, 16))
        result = {
            "exposure": "EXPOSED_REGRESSION_ONLY",
            "construction": "synthetic, paired route availability",
            "seed_commitment": pin,
            "architectures": data,
            "promotion_eligible": False,
            "certifications": 0,
            "seconds": round(time.perf_counter() - start, 3),
        }
        (OUT / "enterprise_network.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )
