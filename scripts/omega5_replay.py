"""Same-input ablation of positive execution evidence. Verify both Omega IV manifests."""

import json
import random
from collections import Counter, defaultdict
from pathlib import Path

from backend.evaluation.failure_origin import upper_tail
from backend.investigator.execution_path import path_window, rank_path_loss
from scripts import titan_path_holdout as parallel
from scripts import titan_path_transfer as pipeline
from scripts.omega4_score import _simple, credit, digest, predict
from scripts.omega5_score import LAB, sources
from scripts.titan_path_switch import rank_switch


def rank_emergence(before, after):
    """One-sided site activation on matched operations. Pure deletion cannot create it."""
    prior = {t for ts in before.calls.values() for t in ts}
    if any(not prior.isdisjoint(group) for group in after.calls.values()):
        raise ValueError("overlapping traces")
    terms = before.hits.keys() | after.hits.keys()
    live = {route for route, site in before.hits.keys() & after.hits.keys()}
    scores = {}
    for key in terms:
        route, _ = key
        n, m = len(after.calls.get(route, ())), len(before.calls.get(route, ()))
        a, b = len(after.hits.get(key, ())), len(before.hits.get(key, ()))
        if route not in live or not n or not m or a * m <= b * n:
            continue
        p = upper_tail(a, b, n, m)
        if p <= 0.01 / len(terms):
            scores[route[0]] = max(scores.get(route[0], -1), -p)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [] if len(ranked) > 1 and ranked[0][1] == ranked[1][1] else ranked


def _case(module, i):
    rng = random.Random(module.SEED + i)
    if module is pipeline:
        fault = i % 8 if i % 8 < 4 else None
        muted = str((i // 8) % 4) if i % 8 in (5, 7) else None
        spans, sites, _ = module._observe(rng, "old", None, 0)
        current, live, _ = module._observe(rng, "new", fault, rng.uniform(0.4, 1.0))
        target = str(fault) if fault is not None else None
    else:
        service = module._inputs(0)[i % 4][1]
        target = service if i < 64 else None
        muted = service if i >= 96 else None
        spans, sites, _ = module._observe(rng, "old")
        current, live, _ = module._observe(rng, "new", target)
    if muted is not None:
        freq = Counter(r[-1] for r in sites if r[2] == muted)
        common = 48 if module is pipeline else max(freq.values())
        removed = rng.choice(sorted(k for k, n in freq.items() if n == common))
        live = [r for r in live if r[2:] != (muted, removed)]
    return (spans, sites, current, live), target, muted


def compare(module, receipt):
    groups, manifest = defaultdict(Counter), []
    for i in range(128):
        data, target, muted = _case(module, i)
        before, after = path_window(*data[:2]), path_window(*data[2:])
        old = (
            predict(before, after)
            if module is pipeline
            else {
                "operation": _simple(before, after, "operation"),
                "loss": rank_path_loss(before, after),
                "switch": rank_switch(before, after),
            }
        )
        manifest.append([digest(data), digest(old)])
        ranks = {
            "loss": rank_path_loss(before, after),
            "switch": rank_switch(before, after),
            "gain": _simple(after, before, "operation"),
            "emergence": rank_emergence(before, after),
        }
        scores = groups[
            "faults"
            if target is not None
            else "selective"
            if muted is not None
            else "stable"
        ]
        scores["n"] += 1
        for name, rank in ranks.items():
            scores[name + "_hits"] += credit(rank, target)
            scores[name + "_decisions"] += int(bool(rank))
    archive = Path("docs/engineering/titan_omega_iv") / receipt
    if digest(manifest) != json.loads(archive.read_text())["manifest"]:
        raise ValueError("Omega IV inputs or predictions differ")
    return {"manifest": digest(manifest), "groups": groups}


if __name__ == "__main__":
    report = {
        "sources": sources(__file__, parallel.__file__, pipeline.__file__),
        "pipeline": compare(pipeline, "transfer.json"),
        "parallel": compare(parallel, "holdout.json"),
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "replay.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["pipeline"], report["parallel"])
