"""Coordinator scoring. Historical generator copied unchanged from the G17 evaluation."""

import hashlib
import json
import random
import time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import (
    _certify_root_causes,
    run_robust_adaptive_investigation,
)
from backend.investigator.belief_investigator import run_belief_state_investigation
from backend.investigator.evidence_model import (
    EvidenceSourceKind,
    OperationalEvidenceRecord,
)
from scripts.genesis13_acquisition import NOW, SENSORS, D, H
from scripts.genesis17_eval_suite import _load_seeds, _rec
from scripts.genesis18_policy import investigate

DEST = Path("docs/engineering/genesis_xviii")
BUDGETS = ((4, 8), (4, 10), (5, 10), (5, 14), (6, 28))


def original(seed_hex):
    rng = random.Random(int(seed_hex, 16))
    groups = (
        "mixed",
        "silent",
        "misleading",
        "shared",
        "single",
        "clean",
        "repeated",
        "false_negative_drop",
    )
    cases = []
    for _ in range(56):
        keys = list(SENSORS)
        n_svc = rng.choice([5, 6, 7, 8])
        names = [f"svc-{rng.randrange(10**8)}" for _ in range(n_svc)]
        gw, a, b, c, healthy = names[0], names[1], names[2], names[3], names[4]
        for group in groups:
            costs = {H: 1, D: rng.randint(1, 2), **{k: rng.randint(1, 6) for k in keys}}
            menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {
                k: [] for k in costs
            }
            truth: set[tuple[str, str]] = set()
            edges = [[gw, a], [gw, b], [b, c]] + [[gw, x] for x in names[4:]]
            if group == "shared":
                menu[H] = [
                    _rec(H, s, healthy=False, status_code=503) for s in (a, b)
                ] + [_rec(H, c, availability="UNAVAILABLE")]
                edges = [[a, c], [b, c]]
            elif group == "clean":
                menu[H] = [_rec(H, s, healthy=True, status_code=200) for s in names]
            else:
                menu[H] = [_rec(H, gw, healthy=False, status_code=502)]
                ks = rng.sample(keys, 1 if group == "single" else 2)
                if group == "repeated":
                    ks[1] = ks[0]
                for idx_s, (s, k) in enumerate(zip((a, b), ks, strict=False)):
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
                    if group == "false_negative_drop" and idx_s == 0:
                        menu[k].append(_rec(k, s, availability="UNAVAILABLE"))
                    else:
                        menu[k].append(_rec(k, s, **payload))
                        truth.add((s, fc))
                for extra in names[5:]:
                    menu[H].append(_rec(H, extra, healthy=True, status_code=200))
            menu[D] = [_rec(D, gw, edges=edges)]
            for k, pl in (
                ("postgresql_observation", {"reachable": True, "contended": False}),
                ("resource_queue_metrics", {"saturated": False}),
                ("deployment_config_change", {"config_mismatch": False}),
                (
                    "application_logs",
                    {
                        "total_lines": 80,
                        "error_count": 0,
                        "error_ratio": 0.0,
                        "error_categories": {},
                    },
                ),
            ):
                if not menu[k]:
                    menu[k] = [_rec(k, healthy, **pl)]
            cases.append((group, menu, costs, truth))

    return cases


def stress(seed):
    rng = random.Random(int(seed, 16))
    keys = list(SENSORS)
    for _ in range(32):
        names = rng.sample(range(10**7), 7)
        gateway, *peers = [f"node-{n}" for n in names]
        for group in (
            "no_clues",
            "reversal",
            "correlated",
            "absent_edge",
            "deceptive",
            "overlap",
            "conflict",
            "sensor_outage",
        ):
            costs = {H: 1, D: rng.randint(1, 3), **{k: rng.randint(1, 6) for k in keys}}
            menu = {k: [] for k in costs}
            truth = set()
            targets = rng.sample(
                peers, 3 if group in ("overlap", "correlated", "sensor_outage") else 2
            )
            edges = [[gateway, s] for s in peers]
            if group == "reversal":
                edges = [e[::-1] for e in edges]
            if group == "absent_edge":
                edges = [[gateway, s] for s in peers if s not in targets] + [
                    targets[:2]
                ]
            menu[D] = [_rec(D, gateway, edges=edges)]
            menu[H] = [_rec(H, gateway, healthy=False, status_code=503)]
            common = rng.choice(keys)
            for i, s in enumerate(targets):
                k = common if group == "correlated" and i < 2 else rng.choice(keys)
                fault, payload, hint = SENSORS[k]
                other = rng.choice([j for j in keys if j != k])
                if group == "deceptive" and i == 1:
                    hint = SENSORS[other][2]
                elif group == "conflict":
                    hint = {**hint, **SENSORS[other][2]}
                elif group == "no_clues" or rng.random() < 0.30:
                    hint = {}
                menu[H].append(
                    _rec(H, s, healthy=False, status_code=503, body_fields=hint)
                )
                menu[k].append(
                    _rec(
                        k,
                        s,
                        **(
                            {"availability": "UNAVAILABLE"}
                            if group == "sensor_outage" and i == 1
                            else payload
                        ),
                    )
                )
                truth.add((s, fault))
            for records in menu.values():
                rng.shuffle(records)
            yield group, dict(rng.sample(list(menu.items()), len(menu))), costs, truth


def success(group, report, got, truth):
    if group == "shared":
        return report.decision == "ABSTAIN" and not got
    return got == truth and (
        group == "false_negative_drop" or report.decision != "ABSTAIN"
    )


def result(roots):
    return {(r["service"], r["fault_class"]) for r in roots}


def alternatives(group, menu, truth):
    for size in range(5):
        for kinds in combinations(SENSORS, size):
            used = (H,) if group == "clean" and size == 0 else (H, D, *kinds)
            records = [r for k in used for r in menu[k]]
            report = ce.analyze_operational_evidence(
                records, now=NOW, detect_latent_confounders=True
            )
            got = result(_certify_root_causes(report, records, NOW)[0])
            if success(group, report, got, truth):
                yield used


def run(cases):
    stats = defaultdict(lambda: defaultdict(Counter))
    gaps = defaultdict(list)
    costs_cpu = Counter()
    predictions = hashlib.sha256()
    inputs = hashlib.sha256()
    paired = defaultdict(list)
    for ix, (group, menu, prices, truth) in enumerate(cases):
        inputs.update(repr((menu, prices, sorted(truth))).encode())
        latent = truth | {
            (r.target_service, SENSORS[k][0])
            for k in SENSORS
            for r in menu[k]
            if r.availability == "UNAVAILABLE"
        }
        winners = list(alternatives(group, menu, truth))
        for limit, budget in BUDGETS:
            label = f"p{limit}_c{budget}"
            options = [
                sum(prices[k] for k in kinds)
                for kinds in winners
                if len(kinds) <= limit
            ]
            feasible = min(options, default=100) <= budget
            scores = {}
            for subset in ("all", group):
                stats[label][subset].update(
                    n=1,
                    feasible=int(feasible),
                    min_cost_sum=min(options) if feasible else 0,
                    full=sum(len(x) == 6 for x in winners),
                )
            for name, fn in (
                ("g15", run_robust_adaptive_investigation),
                ("g16_g17", run_belief_state_investigation),
                ("fixed", None),
                ("factorized", None),
                ("joint", None),
            ):
                start = time.process_time()
                out = (
                    fn(
                        available_probes=menu,
                        probe_costs=prices,
                        max_probes=limit,
                        max_cost_units=budget,
                        now=NOW,
                    )
                    if fn
                    else investigate(menu, prices, limit, budget, NOW, name)
                )
                costs_cpu[name] += time.process_time() - start
                used = out["probed_kinds"]
                price = out["probe_cost_units"]
                assert (
                    price == sum(prices[k] for k in used) <= budget
                    and len(used) == len(set(used)) <= limit
                )
                report = out["report"]
                got = result(out["certifiable_root_causes"])
                ok = success(group, report, got, truth)
                predictions.update(
                    repr((name, used, price, report.decision, sorted(got))).encode()
                )
                scores[name] = int(ok)
                for subset in ("all", group):
                    agg = stats[label][subset]
                    agg.update(
                        {
                            name + "_ok": int(ok),
                            name + "_within": int(feasible and ok),
                            name + "_all_faults": int(
                                success(group, report, got, latent)
                            ),
                            name + "_cost": price,
                            name + "_unsupported": len(got - latent),
                            name + "_abstain": int(report.decision == "ABSTAIN"),
                        }
                    )
                    if name == "joint" and out.get("model_completion") is not None:
                        agg.update(bound_count=1, model_sum=out["model_completion"])
                if not ok and name == "g16_g17":
                    required = {
                        k
                        for k in SENSORS
                        if any(
                            (r.target_service, SENSORS[k][0]) in truth
                            for r in menu[k]
                            if r.availability == "OBSERVED"
                        )
                    }
                    reason = (
                        ("not_diagnosable" if not winners else "insufficient_budget")
                        if not feasible
                        else ("missed_witness" if required - set(used) else "inference")
                    )
                    gaps[label].append(
                        [
                            ix,
                            group,
                            reason,
                            price,
                            sorted(set(used) & set(SENSORS)),
                            sorted(required - set(used)),
                        ]
                    )
            paired[label].append(
                [
                    int(feasible),
                    *(
                        scores["joint"] - scores[k]
                        for k in ("g15", "g16_g17", "fixed", "factorized")
                    ),
                ]
            )
    rng = np.random.default_rng(1501)
    for label, delta in paired.items():
        a = np.array(delta).reshape(-1, 8, 5)
        sample = a[rng.integers(len(a), size=(2000, len(a)))].reshape(2000, -1, 5)
        change = sample[:, :, 1:] * sample[:, :, :1]
        for j, tag in enumerate(("g15", "g16_g17", "fixed", "factorized")):
            diff = change[:, :, j].sum(axis=1) / sample[:, :, 0].sum(axis=1)
            stats[label]["all"][tag + "_paired_delta_ci95"] = np.quantile(
                diff, [0.025, 0.975]
            ).tolist()
    return {
        "budgets": stats,
        "cpu_s": costs_cpu,
        "inputs": inputs.hexdigest(),
        "predictions": predictions.hexdigest(),
        "g17_misses": gaps,
    }


if __name__ == "__main__":
    seeds = json.loads(Path(".venv/g18/seeds.json").read_text())
    for name, cases in (
        ("historical", original(_load_seeds()["adaptive_oracles_xvii1"])),
        ("fresh", stress(seeds["adaptive_oracles_xviii1"])),
    ):
        data = run(cases)
        (DEST / f"adaptive_{name}.json").write_text(
            json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n"
        )
        for label, subset in data["budgets"].items():
            print(
                name,
                label,
                *[
                    subset["all"][k]
                    for k in (
                        "feasible",
                        "g16_g17_within",
                        "joint_within",
                        "joint_unsupported",
                    )
                ],
                flush=True,
            )
