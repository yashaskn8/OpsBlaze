"""Matched offline witness-menu evaluation; never used by a production path."""

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import time

import numpy as np
from scripts.genesis18_batch import D, NOW, Meter, reusable, systems
from scripts.genesis18_policy import investigate as joint
from scripts.genesis18_policy_eval import (
    alternatives, result, run_belief_state_investigation, stress, success,
)
from scripts.genesis19_witness_menu import investigate

DEST = Path("docs/engineering/genesis_xix")
BUDGETS = ((4, 10), (5, 10), (5, 14), (6, 28))


def run():
    seed = json.loads(Path("docs/engineering/genesis_xviii/batch_protocol.json").read_text())["seed"]
    batches = list(systems(seed))
    scenarios = [
        ("exposed_batch_cold", [[("batch", *x) for x in batch] for batch in batches], False),
        ("exposed_batch_pooled", [[("batch", *x) for x in batch] for batch in batches], True),
    ]
    cases = list(stress("6315d6a1e4578b32"))
    scenarios.append(("same_generator_new_seed", [
        [(family, None, menu, prices, truth) for family, menu, prices, truth in cases[i:i + 8]]
        for i in range(0, len(cases), 8)
    ], False))
    out = {}
    for name, clusters, pool in scenarios:
        menus = {
            id(menu): list(alternatives(family, menu, truth))
            for batch in clusters for family, _, menu, _, truth in batch
        }
        for nread, budget in BUDGETS:
            rows = defaultdict(Counter)
            strata = defaultdict(lambda: defaultdict(Counter))
            cluster_deltas = []
            receipts = []
            latency = defaultdict(list)
            for block in clusters:
                by_method = {}
                for method in ("g17", "joint", "soft_menu"):
                    saved = record = None
                    decisions = []
                    for fam, binding, menu, prices, truth in block:
                        fresh_cache = record if (pool and reusable(saved, binding, record, NOW)) else None
                        reuse = fresh_cache is not None
                        meter = Meter(menu, fresh_cache, prices, nread, budget)
                        limit, money = nread + int(reuse), budget + prices[D] * int(reuse)
                        start = time.perf_counter()
                        if method == "g17":
                            data = run_belief_state_investigation(
                                available_probes=meter, probe_costs=prices,
                                max_probes=limit, max_cost_units=money, now=NOW,
                            )
                        else:
                            policy = joint if method == "joint" else investigate
                            data = policy(meter, prices, limit, money, NOW)
                        latency[method].append(1000 * (time.perf_counter() - start))
                        if D in meter.paid:
                            saved, record = binding, menu[D][0]
                        assert data["probe_cost_units"] == meter.spent + prices[D] * meter.reused
                        assert len(data["probed_kinds"]) == len(meter.paid) + meter.reused
                        roots = result(data["certifiable_root_causes"])
                        ok = int(success(fam, data["report"], roots, truth))
                        oracle = any(
                            len(sub) - int(reuse and D in sub) <= nread and
                            sum(prices[k] for k in sub if not (reuse and k == D)) <= budget
                            for sub in menus[id(menu)]
                        )
                        assert not ok or oracle
                        receipts.append((method, sorted(roots), meter.paid, meter.spent, ok))
                        decisions.append(ok)
                        counts = dict(n=1, correct=ok, feasible=int(oracle),
                                      observed_roots=len(roots), issued_any=int(bool(roots)),
                                      incorrect_roots=len(roots - truth), any_incorrect=int(bool(roots - truth)),
                                      abstained=int(data["report"].decision == "ABSTAIN"),
                                      cost=meter.spent, reads=len(meter.paid), reused=int(meter.reused))
                        rows[method].update(counts)
                        strata[fam][method].update(counts)
                    by_method[method] = decisions
                cluster_deltas.append(np.subtract(by_method["soft_menu"], by_method["joint"]).sum())
            n = rows["joint"]["n"]
            deltas = np.array(cluster_deltas)
            bootstrap = np.random.default_rng(8456).choice(deltas, (4000, len(deltas))).sum(axis=1) / n
            table = dict(counts=rows, families=strata, paired_delta_vs_joint_ci95=np.quantile(
                bootstrap, [.025, .975]).tolist(), latency_ms={k:np.quantile(v, [.5, .95, .99]).tolist()
                for k,v in latency.items()}, receipts_sha256=hashlib.sha256(
                    json.dumps(receipts, separators=(",", ":")).encode()).hexdigest())
            out[f"{name}_r{nread}_c{budget}"] = table
            (DEST / "witness_menus.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
            print(name, nread, budget, {k:v["correct"] for k,v in rows.items()}, flush=True)


if __name__ == "__main__":
    run()
