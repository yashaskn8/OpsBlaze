"""Simulation of sharing one paid topology observation across simultaneous inquiries.

The simulator owns immutable snapshot identity and the authorized tenant boundary.
No snapshot service or request authorization is implemented here.
"""

import hashlib
import json
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from scripts.genesis18_policy_eval import (
    D,
    DEST,
    H,
    NOW,
    SENSORS,
    _rec,
    investigate,
    result,
    run_belief_state_investigation,
    success,
)


@dataclass(frozen=True)
class Binding:
    tenant: str
    service: str
    revision: str
    source: str
    collector: str


def reusable(saved, request, record, now):
    return (
        saved == request
        and all(
            (
                request.tenant,
                request.revision,
                request.service,
                request.source,
                request.collector,
            )
        )
        and record.target_service == request.service
        and record.source_kind == D
        and record.source_id == request.source
        and record.source_version == request.collector
        and record.observed_at <= record.ingested_at <= now
        and record.freshness(now) == "FRESH"
    )


class Meter(dict):
    """Expose keys only until a planner pays. Reject the first excess call before access."""

    def __init__(self, menu, snapshot, tariff, limit, budget):
        super().__init__(dict.fromkeys(menu))
        self.data = menu
        self.snapshot = snapshot
        self.tariff = tariff
        self.limit = limit
        self.budget = budget
        self.paid = []
        self.spent = 0
        self.reused = False

    def __getitem__(self, key):
        if key == D and self.snapshot is not None:
            self.reused = True
            return [self.snapshot]
        if key in self.paid:
            # G17 inspects the returned records a second time for availability.
            return super().__getitem__(key)
        if self.spent + self.tariff[key] > self.budget or len(self.paid) >= self.limit:
            raise ValueError("excess call")
        self.paid.append(key)
        self.spent += self.tariff[key]
        self[key] = self.data[key]
        return super().__getitem__(key)

    def get(self, key, default=None):
        return self[key] if key in self else default


def systems(seed):
    rng = random.Random(int(seed, 16))
    keys = list(SENSORS)
    for i in range(64):
        gateway, *nodes = [
            f"unit-{j}" for j in rng.sample(range(10**7), rng.randint(6, 10))
        ]
        edges = [[gateway, s] for s in nodes]
        tenant = f"team-{i}"
        costs = {H: 1, D: rng.randint(1, 3), **{k: rng.randint(1, 6) for k in keys}}
        batch = []
        for j in range(4):
            change = i % 4 == 0 and j >= 2
            binding = Binding(
                tenant, gateway, "v2" if change else "v1", D, "collector-v1"
            )
            links = edges + [[nodes[-1], nodes[0]]] if change else edges
            menu = {k: [] for k in costs}
            menu[D] = [_rec(D, gateway, edges=links)]
            menu[H] = [_rec(H, gateway, healthy=False, status_code=502)]
            truth = set()
            for node in rng.sample(nodes, rng.choice([1, 2, 2, 3])):
                kind = rng.choice(keys)
                fault, payload, hint = SENSORS[kind]
                draw = rng.random()
                if draw < 0.38:
                    hint = {}
                elif draw < 0.60:
                    hint = SENSORS[rng.choice([k for k in keys if k != kind])][2]
                menu[H].append(
                    _rec(H, node, healthy=False, status_code=503, body_fields=hint)
                )
                menu[kind].append(
                    _rec(
                        kind,
                        node,
                        **(
                            {"availability": "UNAVAILABLE"}
                            if rng.random() < 0.05
                            else payload
                        ),
                    )
                )
                truth.add((node, fault))
            batch.append((binding, menu, costs, truth))
        yield batch


def replay(batch, planner, pool, limit, budget, digest):
    saved = None
    record = None
    stats = Counter()
    for binding, menu, prices, truth in batch:
        cached = record if pool and reusable(saved, binding, record, NOW) else None
        meter = Meter(menu, cached, prices, limit, budget)
        # Existing policies book all records. Only the already purchased snapshot
        # is an extra record. The meter independently enforces original call limits.
        count = limit + int(cached is not None)
        units = budget + (prices[D] if cached is not None else 0)
        if planner == "g17":
            out = run_belief_state_investigation(
                available_probes=meter,
                probe_costs=prices,
                max_probes=count,
                max_cost_units=units,
                now=NOW,
            )
        else:
            out = investigate(meter, prices, count, units, NOW)
        assert out["probe_cost_units"] == meter.spent + prices[D] * meter.reused
        assert len(out["probed_kinds"]) == len(meter.paid) + meter.reused
        if D in meter.paid:
            saved, record = binding, menu[D][0]
        got = result(out["certifiable_root_causes"])
        report = out["report"]
        digest.update(
            repr((sorted(got), report.decision, meter.paid, meter.reused)).encode()
        )
        stats.update(
            n=1,
            correct=int(success("batch", report, got, truth)),
            calls=len(meter.paid),
            cost=meter.spent,
            abstain=int(report.decision == "ABSTAIN"),
            reused=int(meter.reused),
            unsupported=len(got - truth),
        )
    return stats


def run(seed):
    rows = list(systems(seed))
    rng = np.random.default_rng(2112)
    samples = rng.integers(len(rows), size=(3000, len(rows)))
    digest = hashlib.sha256()
    out = {}
    cpu = defaultdict(float)
    for p, c in ((4, 10), (5, 14), (6, 28)):
        scores = {}
        n = {}
        for method in ("g17", "joint"):
            for mode in ("cold", "pooled"):
                t = time.process_time()
                key = method + "_" + mode
                data = [
                    replay(batch, method, mode == "pooled", p, c, digest)
                    for batch in rows
                ]
                cpu[key] += time.process_time() - t
                scores[key] = Counter()
                for item in data:
                    scores[key].update(item)
                n[key] = np.array([v["correct"] for v in data])
                if mode == "pooled":
                    delta = (n[key] - n[method + "_cold"])[samples].mean(axis=1) / 4
                    scores[key]["paired_gain_ci95"] = np.quantile(
                        delta, [0.025, 0.975]
                    ).tolist()
        out[f"p{p}_c{c}"] = scores
    return {"panels": out, "cpu_s": cpu, "predictions_sha256": digest.hexdigest()}


if __name__ == "__main__":
    config = json.loads((DEST / "batch_protocol.json").read_text())
    (DEST / "batch.json").write_text(
        json.dumps(run(config["seed"]), indent=2, sort_keys=True) + "\n"
    )
