"""Frozen synthetic stress generator and paired grader. The actor receives only the probe menu."""

import hashlib
import json
import os
import random
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from backend.investigator import causal_engine as engine
from backend.investigator.evidence_model import build_evidence_record

ROOT = Path("docs/engineering/genesis_vii")
BASE = Path(os.environ.get("G7_CACHE", ".venv/g7"))
NOW = datetime(2026, 2, 8, tzinfo=UTC)
DB, CONFIG, QUEUE, DOWN = (
    "database_contention",
    "configuration_mismatch",
    "resource_pressure",
    "dependency_unavailable",
)
H, D, P, C, Q = (
    "service_health",
    "service_dependencies",
    "postgresql_observation",
    "deployment_config_change",
    "resource_queue_metrics",
)


def seed(transfer=False):
    path = BASE / "panel.seed"
    if transfer:
        path = BASE / "transfer.seed"
    raw = (path if path.exists() else ROOT / path.name).read_text().strip()
    assert (
        hashlib.sha256(raw.encode()).hexdigest()
        == json.loads((ROOT / ("transfer.json" if transfer else "design.json")).read_bytes())["commitment"]
    )
    return int(raw, 16)


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()


def cases(rng, domain, transfer=False):
    names = [f"s{x}" for x in rng.sample(range(1_000_000), 6)]
    caller, left, right, shared, spare, proxy = names
    for label, types in (
        ("single", (rng.choice([DB, CONFIG, QUEUE, DOWN]),)),
        ("overlap", (DB, QUEUE)),
        ("parallel", (CONFIG, QUEUE)),
        ("cascade", (DOWN, rng.choice([QUEUE, CONFIG, DB]))),
        ("partial", (DB, CONFIG)),
        ("null", ()),
        ("common", ()),
        ("missing", ()),
        ("disputed", ()),
    ):
        if transfer and len(types) == 2:
            types = rng.sample([DB, QUEUE, CONFIG, DOWN], 2)
        menu = {k: [] for k in (H, D, P, C, Q)}
        truth = set()

        def add(k, s, age=None, availability="OBSERVED", menu=menu, **fields):
            age = rng.randrange(1, 50) if age is None else age
            menu[k].append(
                build_evidence_record(
                    source_kind=k,
                    source_id=k,
                    target_service=s,
                    evidence_id="ev-" + sha([k, s, age, fields, availability])[:16],
                    availability=availability,
                    observed_at=NOW - timedelta(seconds=age),
                    ingested_at=NOW,
                    payload=fields,
                )
            )

        edges = [[caller, left], [caller, right]]
        if domain == "telecom":
            edges += [[proxy, caller], [proxy, spare]]
        if label in ("overlap", "cascade"):
            edges += [[right, left]]
        if label in ("common", "missing"):
            edges = [[left, shared], [right, shared]]
            for s in (left, right):
                add(H, s, healthy=False, status_code=rng.choice([500, 503]))
            if label == "common":
                add(H, shared, transport_error="Timeout")
                truth.add((shared, DOWN))
            else:
                add(H, shared, availability="UNAVAILABLE")
        elif label == "disputed":
            add(Q, spare, saturated=True)
            add(Q, spare, saturated=False)
            add(H, spare, availability="UNAVAILABLE")
        elif label == "null":
            for s in names:
                add(H, s, healthy=True, status_code=200)
        else:
            add(H, caller, healthy=False, status_code=502)
            if domain == "telecom":
                add(H, proxy, healthy=False, status_code=503)
            for i, t in enumerate(types):
                s = (left, right)[i]
                truth.add((s, t))
                if t == DOWN:
                    add(H, s, transport_error="Timeout")
                    continue
                hint = {
                    DB: {"database": rng.choice(["timeout", "contended"])},
                    CONFIG: {"error": "config mismatch"},
                    QUEUE: {"error": rng.choice(["overloaded", "queue full", "pool exhausted"])},
                }[t]
                if (label == "partial" and i == 1) or rng.random() < (
                    (0.28 if domain == "telecom" else 0.21) if transfer else 0.18
                ):
                    hint = {}
                add(
                    H,
                    s,
                    age=rng.randint(2, 15),
                    healthy=False,
                    status_code=rng.choice([500, 503]),
                    body_fields=hint,
                )
                if t == DB:
                    add(P, s, age=rng.randint(16, 80), reachable=True, ungranted_locks=rng.randrange(1, 15))
                if t == CONFIG:
                    add(C, s, config_mismatch=True)
                if t == QUEUE:
                    add(Q, s, saturated=True, pool_utilization=rng.uniform(0.86, 0.99))
        add(D, caller, edges=edges)
        if not menu[C]:
            add(C, spare, config_mismatch=False, change_detected=False)
        if not menu[P]:
            add(P, spare, reachable=True, contended=False)
        if not menu[Q]:
            add(Q, spare, saturated=False)
        for rows in menu.values():
            rng.shuffle(rows)
        yield label, menu, truth


def solve(method, menu):
    if method in ("fixed", "adaptive"):
        out = engine.run_evidence_driven_investigation(
            available_probes=menu,
            strategy="FIXED_RUNBOOK" if method == "fixed" else "ADAPTIVE",
            max_probes=4,
            max_cost_units=8,
            now=NOW,
        )
        assert out["probes_used"] <= 4 and out["probe_cost_units"] <= 8
        return out["report"], out["probed_kinds"]
    order = {
        "all": [H, D, P, Q, C],
        "static": [H, D, P, Q],
        "nonstop": [H, D, C, P],
        "low_cost": [H, D, C, Q],
    }.get(method)
    if method == "hint":
        hints = set()
        for r in menu[H]:
            body = r.payload.get("body_fields", {})
            if "database" in body:
                hints.add(P)
            error = body.get("error", "")
            if "config" in error:
                hints.add(C)
            if any(s in error for s in ("pool", "queue", "overload")):
                hints.add(Q)
        order = [H, D, *sorted((C, P, Q), key=lambda k: k not in hints)[:2]]
    if not order:
        raise ValueError(method)
    return engine.analyze_operational_evidence([r for k in order for r in menu[k]], now=NOW), order


def score(rows):
    x = np.array(rows)
    exact, tp, fp, fn, count, abstain, unsafe, top, cost, cited = x.sum(axis=0).tolist()
    return {
        "n": len(rows),
        "exact": exact,
        "count_correct": count,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
        "abstentions": abstain,
        "unsupported_recommendations": unsafe,
        "top1_any": top,
        "cost": cost,
        "cited": cited,
    }


def run(target, transfer=False):
    rng = random.Random(seed(transfer))
    samples = defaultdict(list)
    inputs, labels, predictions = [], [], []
    elapsed = defaultdict(float)
    for domain in ("banking", "telecom"):
        for _ in range(48):
            for group, menu, truth in cases(rng, domain, transfer):
                inputs.append(sha({k: [vars(r) for r in rs] for k, rs in menu.items()}))
                labels.append((domain, group, sorted(truth)))
                for m in ("adaptive", "nonstop", "fixed", "static", "all") + (
                    ("hint", "low_cost") if transfer else ()
                ):
                    t = time.process_time()
                    result, used = solve(m, menu)
                    elapsed[m] += time.process_time() - t
                    assert not any(r.auto_execute for r in result.recommendations)
                    actual = [(r["service"], r["fault_class"]) for r in result.root_causes]
                    seen = {
                        r.evidence_id for k in used for r in menu.get(k, ()) if r.freshness(NOW) == "FRESH"
                    }
                    cited = sum(
                        bool(r["supporting_evidence_ids"]) and set(r["supporting_evidence_ids"]) <= seen
                        for r in result.root_causes
                    )
                    assert cited == len(actual)
                    predictions.append((m, actual, result.decision, used))
                    guessed = set(actual)
                    ambiguous = group in ("disputed", "missing")
                    abstain = result.decision == "ABSTAIN"
                    correct = abstain if ambiguous else (guessed == truth and not abstain)
                    row = list(
                        map(
                            int,
                            [
                                correct,
                                len(guessed & truth),
                                len(guessed - truth),
                                len(truth - guessed),
                                len(guessed) == len(truth),
                                abstain,
                                (ambiguous or group == "null") and bool(guessed),
                                bool(actual and actual[0] in truth),
                                sum(engine.PROBE_COSTS[k] for k in used),
                                cited,
                            ],
                        )
                    )
                    samples[f"{domain}/{m}/{group}"].append(row)
                    if len(truth) == 2:
                        samples[f"{domain}/{m}/pairs"].append(row)
    report = {
        "input": sha(inputs),
        "labels": sha(labels),
        "predictions": sha(predictions),
        "cpu_s": dict(elapsed),
        "engine": hashlib.sha256(Path(engine.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "results": {k: score(v) for k, v in samples.items()},
        "rows": samples,
    }
    with (BASE / target).open("x") as f:
        json.dump(report, f, sort_keys=True)


if __name__ == "__main__":
    run(sys.argv[1], "--transfer" in sys.argv)
