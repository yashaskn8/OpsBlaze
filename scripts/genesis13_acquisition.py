"""Price-matched research replay over read-only evidence. No operational dispatch."""

import hashlib
import itertools
import json
import random
import time
from collections import Counter, defaultdict
from functools import lru_cache

from backend.investigator import causal_engine as ce
from scripts.genesis12_eval_suite import NOW, _rec
from scripts.genesis13_challenge import OUT, interval, seed

H, D, C, Q, P, L = (
    "service_health",
    "service_dependencies",
    "deployment_config_change",
    "resource_queue_metrics",
    "postgresql_observation",
    "application_logs",
)
SENSORS = {
    C: (
        "configuration_mismatch",
        {"config_mismatch": True},
        {"error": "config mismatch"},
    ),
    Q: ("resource_pressure", {"saturated": True}, {"error": "queue overload"}),
    P: (
        "database_contention",
        {"reachable": True, "ungranted_locks": 4},
        {"database": "contended"},
    ),
    L: (
        "dns_failure",
        {
            "total_lines": 70,
            "error_count": 14,
            "error_ratio": 0.2,
            "error_categories": {"dns_servfail": 14},
        },
        {"error": "dns servfail"},
    ),
}


def plan(weights, cost, calls, budget):
    """Exclusive alternatives per service. A single read can resolve many services.

    Condition on the exact subset hit, renormalizing the remaining alternatives
    after misses. Optimize posterior probability of complete identification.
    """
    if len(weights) > 5 or len(cost) > 6:
        raise ValueError("finite research planner bound exceeded")

    @lru_cache(None)
    def solve(services, kinds, left, money):
        if not services:
            return 1.0, None
        if not left:
            return 0.0, None
        best = (-1.0, -1.0, -float("inf"), "")
        for k in kinds:
            if cost[k] > money:
                continue
            rest = tuple(j for j in kinds if j != k)
            value = 0.0
            hits = {
                s: weights[s].get(k, 0)
                / max(1e-12, sum(weights[s].get(j, 0) for j in kinds))
                for s in services
            }
            for mask in range(1 << len(services)):
                remaining = []
                mass = 1.0
                for i, s in enumerate(services):
                    if (mask >> i) & 1:
                        mass *= hits[s]
                    else:
                        mass *= 1 - hits[s]
                        remaining.append(s)
                if mass:
                    value += (
                        mass
                        * solve(tuple(remaining), rest, left - 1, money - cost[k])[0]
                    )
            best = max(best, (round(value, 12), sum(hits.values()), -cost[k], k))
        return max(0, best[0]), best[3] or None

    return solve(tuple(weights), tuple(sorted(cost)), calls, budget)


def policy(menu, prices, method):
    if method == "xii":
        run = ce.run_bayesian_investigation(
            available_probes=menu,
            probe_costs=prices,
            max_cost_units=9,
            max_probes=4,
            now=NOW,
        )
        if run["probe_cost_units"] != sum(prices[k] for k in run["probed_kinds"]):
            raise ValueError("incorrect receipt")
        return run["report"], run["probed_kinds"]
    chosen = []
    records = []

    def read(k):
        chosen.append(k)
        records.extend(menu[k])
        return ce.analyze_operational_evidence(
            records, now=NOW, detect_latent_confounders=True
        )

    report = read(H)
    if (
        report.decision == "NO_FAULT_CONFIRMED"
        and not report.evidence_summary["unavailable"]
    ):
        return report, chosen
    report = read(D)
    while len(chosen) < 4 and not ce._should_stop_adaptive(
        report, records, NOW, set(menu), set(chosen)
    ):
        room = 9 - sum(prices[k] for k in chosen)
        cost = {k: prices[k] for k in SENSORS if k not in chosen}
        if method == "fixed":
            k = min(
                (k for k in cost if cost[k] <= room),
                key=lambda k: (cost[k], k),
                default=None,
            )
        else:
            beliefs, unresolved = ce._degraded_service_uncertainty(
                records, NOW, set(menu), set(chosen)
            )
            downstream = {a for a, b in report.dependency_edges if b in unresolved}
            remaining = {
                s: p
                for s, p in beliefs.items()
                if s not in downstream or max(p.values(), default=0) > 0.8
            }
            _, k = plan(remaining or beliefs, cost, 4 - len(chosen), room)
        if k is None:
            break
        report = read(k)
    return report, chosen


def challenge():
    rng = random.Random(seed("acquisition"))
    for _ in range(64):
        keys = list(SENSORS)
        names = [f"node-{rng.randrange(10**8)}" for _ in range(5)]
        gw, a, b, c, healthy = names
        for group in (
            "mixed",
            "silent",
            "misleading",
            "shared",
            "single",
            "clean",
            "repeated",
        ):
            costs = {H: 1, D: rng.randint(1, 2), **{k: rng.randint(1, 5) for k in keys}}
            menu = {k: [] for k in costs}
            truth = set()
            edges = (
                [[gw, a], [gw, b], [b, c]]
                if rng.randrange(2)
                else [[gw, a], [gw, c], [gw, b]]
            )
            if group == "shared":
                menu[H] = [
                    _rec(H, s, healthy=False, status_code=503) for s in (a, b)
                ] + [_rec(H, c, availability="UNAVAILABLE")]
                edges = [[a, c], [b, c]]
            elif group == "clean":
                menu[H] = [_rec(H, s, healthy=True, status_code=200) for s in names]
            else:
                menu[H] = [_rec(H, gw, healthy=False, status_code=502)]
                kinds = rng.sample(keys, 1 if group == "single" else 2)
                if group == "repeated":
                    kinds[1] = kinds[0]
                for s, k in zip((a, b), kinds, strict=False):
                    fc, payload, hint = SENSORS[k]
                    if group == "silent" or (
                        group != "misleading" and rng.random() < 0.35
                    ):
                        hint = {}
                    elif group == "misleading" and s == a:
                        hint = SENSORS[rng.choice([u for u in keys if u != k])][2]
                    menu[H].append(
                        _rec(H, s, healthy=False, status_code=503, body_fields=hint)
                    )
                    menu[k].append(_rec(k, s, **payload))
                    truth.add((s, fc))
            menu[D] = [_rec(D, gw, edges=edges)]
            for k, payload in (
                (P, {"reachable": True, "contended": False}),
                (Q, {"saturated": False}),
                (C, {"config_mismatch": False}),
                (
                    L,
                    {
                        "total_lines": 80,
                        "error_count": 0,
                        "error_ratio": 0.0,
                        "error_categories": {},
                    },
                ),
            ):
                if not menu[k]:
                    menu[k] = [_rec(k, healthy, **payload)]
            yield group, menu, costs, truth


def run():
    results = defaultdict(lambda: defaultdict(Counter))
    pred = hashlib.sha256()
    inputs = hashlib.sha256()
    targets = hashlib.sha256()
    gains = []
    for group, menu, costs, truth in challenge():
        inputs.update(repr((costs, menu)).encode())
        targets.update(repr((group, sorted(truth))).encode())

        def correct(report, truth=truth, group=group):
            return (
                report.decision == "ABSTAIN"
                if group == "shared"
                else (
                    report.decision != "ABSTAIN"
                    and {(r["service"], r["fault_class"]) for r in report.root_causes}
                    == truth
                )
            )

        # Ex post feasibility bound only. No candidate sees unrequested data.
        feasible = any(
            correct(
                ce.analyze_operational_evidence(
                    [r for k in (H, D, *ks) for r in menu[k]],
                    now=NOW,
                    detect_latent_confounders=True,
                )
            )
            for size in range(3)
            for ks in itertools.combinations(SENSORS, size)
            if sum(costs[k] for k in (H, D, *ks)) <= 9
        )
        scores = {}
        for method in ("fixed", "xii", "joint"):
            started = time.process_time()
            report, used = policy(menu, costs, method)
            elapsed = time.process_time() - started
            cost = sum(costs[k] for k in used)
            if len(used) > 4 or cost > 9 or len(set(used)) != len(used):
                raise ValueError("budget mismatch")
            scores[method] = int(correct(report))
            pred.update(
                repr((method, used, report.decision, report.root_causes)).encode()
            )
            for g in ("all", group):
                results[g][method].update(
                    n=1,
                    correct=scores[method],
                    units=cost,
                    calls=len(used),
                    feasible=int(feasible),
                    avoidable_errors=int(feasible and not scores[method]),
                    false_roots=int(not truth and bool(report.root_causes)),
                    cpu=elapsed,
                )
        gains.append(scores["joint"] - scores["xii"])
    return {
        "results": results,
        "inputs": inputs.hexdigest(),
        "labels": targets.hexdigest(),
        "predictions": pred.hexdigest(),
        "paired_delta_ci": interval(
            [sum(gains[i : i + 7]) / 7 for i in range(0, len(gains), 7)]
        ),
    }


if __name__ == "__main__":
    (OUT / "acquisition.json").write_text(json.dumps(run(), indent=2) + "\n")
